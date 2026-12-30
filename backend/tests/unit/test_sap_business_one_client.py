"""SAP Business One connector, driven against the mock Service Layer.

SAP Business One is licensed software with no public sandbox, so
`tools/sap_business_one/mock_server.py` stands in at the protocol level and is
served here over real HTTP in a background thread. That keeps the tests
hermetic while exercising what only breaks over the wire: the session cookie,
the token headers, `$metadata` parsing, paging, query translation and error
classification.
"""
import socket
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest
import uvicorn

from app.ai.code_execution.query_params import verify_identity_binds_in_queries
from app.data_sources.clients import sap_business_one_client as b1
from app.data_sources.clients.priority_odata_query import QueryError
from app.data_sources.clients.sap_business_one_client import SapBusinessOneClient, SapBusinessOneError
from app.schemas.data_source_registry import REGISTRY
from tests.unit.test_query_params import IDENTITY_ME, _run_capturing, mode  # noqa: F401  (mode is a fixture)

COMPANY = "SBODEMOUS"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, **config):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", **config))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        pytest.fail("mock SAP Business One server did not start")
    return server, thread, port


def _load_mock():
    """The mock, under a name of its own: other connectors' mocks are also
    files called mock_server.py, and one process may load several."""
    import importlib.util
    name = "sap_business_one_mock_server"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[3] / "tools" / "sap_business_one" / "mock_server.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mock():
    """The mock module: its state, users and seeded rows."""
    return _load_mock()


@pytest.fixture(scope="module")
def server_url(mock):
    server, thread, port = _serve(mock.app)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _fresh(mock):
    """Every test starts signed out, on a server in its default configuration."""
    b1.reset_shared_state()
    mock.STATE.reset()
    mock.STATE.hana = True
    mock.STATE.labels = False
    mock.STATE.session_timeout_minutes = 30.0
    mock.STATE.access_token_seconds = 300.0
    yield
    b1.reset_shared_state()


def _client(server_url, user="manager", password=None, **kw):
    return SapBusinessOneClient(server_url=server_url, company_db=COMPANY, username=user,
                                password=password or user, **kw)


@pytest.fixture
def client(server_url):
    return _client(server_url)


def _orders(mock):
    return mock.ROWS["Orders"]


# ── sign-in with a Business One user ────────────────────────────────────────

def test_connects_and_names_the_company_and_user(client):
    result = client.test_connection()
    assert result["success"] is True, result
    assert COMPANY in result["message"] and "manager" in result["message"]


@pytest.mark.parametrize("kwargs", [
    {"password": "wrong"},
    {"user": "nobody"},
], ids=["bad-password", "unknown-user"])
def test_a_refused_sign_in_fails_the_test_with_the_servers_reason(server_url, kwargs):
    result = _client(server_url, **kwargs).test_connection()
    assert result["success"] is False
    assert "sign-in" in result["message"].lower()


def test_an_unknown_company_database_fails_the_test(server_url):
    result = SapBusinessOneClient(server_url=server_url, company_db="NOSUCHDB",
                                  username="manager", password="manager").test_connection()
    assert result["success"] is False
    assert "company" in result["message"].lower()


@pytest.mark.parametrize("field", ["server_url", "company_db"])
def test_a_missing_address_is_reported_without_a_request(mock, server_url, field):
    args = {"server_url": server_url, "company_db": COMPANY, "username": "manager", "password": "manager"}
    args[field] = ""
    result = SapBusinessOneClient(**args).test_connection()
    assert result["success"] is False
    assert mock.STATE.requests == []


@pytest.mark.parametrize("given, root", [
    ("https://b1.example.com:50000", "https://b1.example.com:50000/b1s/v2"),
    ("b1.example.com:50000/", "https://b1.example.com:50000/b1s/v2"),
    ("https://b1.example.com:50000/b1s/v1", "https://b1.example.com:50000/b1s/v1"),
    ("https://gw.example.com/erp/b1s/v2/", "https://gw.example.com/erp/b1s/v2"),
    ("https://gw.example.com/erp/b1s", "https://gw.example.com/erp/b1s/v2"),
])
def test_the_service_root_is_derived_from_whatever_address_was_typed(given, root):
    assert SapBusinessOneClient(server_url=given, company_db="X").service_root == root


def test_an_address_with_a_version_overrides_the_version_setting():
    client = SapBusinessOneClient(server_url="https://h:50000/b1s/v1", company_db="X", api_version="v2")
    assert client.service_root.endswith("/b1s/v1")


def test_queries_share_one_session(client, mock):
    for _ in range(4):
        client.execute_query("Warehouses?$select=WarehouseCode")
    # A second client for the same user reuses it too: one is built per query.
    _client(client.origin).execute_query("Warehouses?$select=WarehouseCode")
    assert mock.STATE.logins == 1


def test_users_do_not_share_a_session(server_url, mock):
    _client(server_url, "manager").execute_query("Warehouses")
    _client(server_url, "sales").execute_query("Warehouses")
    assert mock.STATE.logins == 2
    assert {r["user"] for r in mock.STATE.requests if r["path"].endswith("/Warehouses")} == {"manager", "sales"}


def test_a_session_the_server_dropped_is_renewed_once(client, mock):
    client.execute_query("Warehouses")
    mock.STATE.sessions.clear()  # the server restarted, or the session idled out
    df = client.execute_query("Warehouses")
    assert len(df) == len(mock.ROWS["Warehouses"])
    assert mock.STATE.logins == 2


def test_a_session_older_than_the_servers_timeout_is_not_reused(client, mock, monkeypatch):
    client.execute_query("Warehouses")
    held = next(iter(b1._SHARED.sessions.values()))
    # Idle for longer than the timeout the server announced at sign-in.
    monkeypatch.setattr(held, "last_used", held.last_used - held.timeout_minutes * 60)
    client.execute_query("Warehouses")
    assert mock.STATE.logins == 2


def test_a_connection_test_signs_in_afresh_and_out_again(client, mock):
    client.execute_query("Warehouses")
    assert client.test_connection()["success"] is True
    assert mock.STATE.logins == 2 and mock.STATE.logouts == 1
    # The shared session the queries use is still live.
    client.execute_query("Warehouses")
    assert mock.STATE.logins == 2


def test_a_password_change_does_not_reuse_the_old_session(server_url, mock):
    _client(server_url).execute_query("Warehouses")
    with pytest.raises(SapBusinessOneError):
        _client(server_url, password="changed").execute_query("Warehouses")


# ── catalog ─────────────────────────────────────────────────────────────────

def test_the_default_catalog_is_the_common_objects_plus_the_companys_own_tables(client, mock):
    names = {t.name for t in client.get_schemas()}
    assert {"Orders", "Invoices", "BusinessPartners", "Items", "JournalEntries"} <= names
    assert "U_BOW_REGIONS" in names            # a user-defined table
    assert "Countries" not in names            # a setup table, outside the common set
    assert "Orders/DocumentLines" in names     # lines get a table of their own
    assert "Orders/DocumentInstallments" not in names


def test_discover_all_lists_every_entity_set_and_collection(server_url, mock):
    names = {t.name for t in _client(server_url, discover_all=True).get_schemas()}
    assert set(mock.ENTITY_SETS) <= names
    assert "Orders/DocumentInstallments" in names


def test_a_typed_list_selects_objects_and_single_collections(server_url):
    tables = _client(server_url, entities="orders, Items/ItemPrices, NoSuchThing").get_schemas()
    assert [t.name for t in tables] == ["Orders", "Orders/DocumentLines", "Items/ItemPrices"]


def test_the_catalog_lists_only_what_the_signed_in_user_may_open(server_url, mock):
    """`$metadata` is the same for everyone; the catalog must not be."""
    manager = {t.name for t in _client(server_url, "manager").get_schemas()}
    sales = {t.name for t in _client(server_url, "sales").get_schemas()}
    denied = mock.USERS["sales"]["denied"]
    assert {"JournalEntries", "JournalEntries/JournalEntryLines", "PurchaseOrders/DocumentLines"} <= manager
    assert not {name for name in sales if name.split("/")[0] in denied}
    assert sales == {name for name in manager if name.split("/")[0] not in denied}


def test_an_object_that_merely_errors_is_kept_in_the_catalog(client, mock, monkeypatch):
    """Only a refusal hides a table: an object that cannot be listed plainly
    (an error that is not about authorization) is still the user's to query."""
    real = mock._entity_query

    def flaky(request, version, user, entity_set, opts):
        if entity_set == "Warehouses":
            raise mock.Refused(400, -1000, "This object cannot be listed without a filter")
        return real(request, version, user, entity_set, opts)

    monkeypatch.setattr(mock, "_entity_query", flaky)
    assert "Warehouses" in {t.name for t in client.get_schemas()}


def test_a_table_carries_its_key_columns_types_and_foreign_keys(client):
    orders = client.get_schema("Orders")
    assert [c.name for c in orders.pks] == ["DocEntry"]
    columns = {c.name: c for c in orders.columns}
    assert columns["DocTotal"].dtype == "Edm.Double"
    assert columns["DocumentLines"].dtype == "Collection(DocumentLine)"
    assert columns["AddressExtension"].dtype == "Complex(AddressExtension)"
    assert [(fk.column.name, fk.references_name, fk.references_column.name) for fk in orders.fks] == [
        ("CardCode", "BusinessPartners", "CardCode")]


def test_an_enum_column_lists_its_members_and_stored_values(client):
    card_type = next(c for c in client.get_schema("BusinessPartners").columns if c.name == "CardType")
    assert card_type.dtype == "Enum(BoCardTypes)"
    assert "cCustomer (C)" in card_type.description and "cSupplier (S)" in card_type.description


def test_a_line_table_records_how_to_reach_its_rows(client):
    lines = client.get_schema("Orders/DocumentLines")
    meta = lines.metadata_json["sap_business_one"]
    assert meta["lines_of"] == "Orders" and meta["collection"] == "DocumentLines"
    assert meta["parent_keys"] == ["DocEntry"] and meta["joinable"] is True
    assert "Quantity" in meta["line_columns"]
    # A collection without its parent's key cannot be joined on the server.
    addresses = client.get_schema("BusinessPartners/BPAddresses").metadata_json["sap_business_one"]
    assert addresses["joinable"] is False


def test_a_table_outside_the_selected_catalog_can_still_be_described(client):
    assert client.get_schema("Countries").name == "Countries"
    assert client.get_schema("Orders/DocumentInstallments").name == "Orders/DocumentInstallments"
    with pytest.raises(ValueError):
        client.get_schema("NoSuchThing")


def test_labels_and_database_tables_are_read_when_the_server_sends_them(client, mock):
    mock.STATE.labels = True
    orders = client.get_schema("Orders")
    assert orders.description == "Sales Order"
    assert orders.metadata_json["sap_business_one"]["db_table"] == "ORDR"
    doc_total = next(c for c in orders.columns if c.name == "DocTotal")
    assert doc_total.description == "Document Total"
    # The stored value comes from the annotation, not the member's position.
    card_type = next(c for c in client.get_schema("BusinessPartners").columns if c.name == "CardType")
    assert "cCustomer (C)" in card_type.description


def test_the_older_protocol_version_gives_the_same_catalog(server_url):
    v2 = {t.name: [c.name for c in t.columns] for t in _client(server_url).get_schemas()}
    b1.reset_shared_state()
    v1 = {t.name: [c.name for c in t.columns] for t in _client(server_url, api_version="v1").get_schemas()}
    assert v1 == v2


def test_metadata_is_read_once_for_many_clients(server_url, mock):
    _client(server_url).get_schemas()
    _client(server_url).get_schema("Orders")
    assert sum(1 for r in mock.STATE.requests if r["path"].endswith("/$metadata")) == 1


def test_a_document_that_is_not_metadata_is_reported():
    with pytest.raises(SapBusinessOneError):
        b1.parse_metadata("<html>login page")


# ── entity queries ──────────────────────────────────────────────────────────

def test_filter_select_order_and_top_are_applied_by_the_server(client, mock):
    df = client.execute_query(
        "Orders?$select=DocEntry,CardCode,DocTotal&$filter=DocTotal gt 50000&$orderby=DocTotal desc&$top=5")
    expected = sorted((o for o in _orders(mock) if o["DocTotal"] > 50000),
                      key=lambda o: o["DocTotal"], reverse=True)[:5]
    assert list(df.columns) == ["DocEntry", "CardCode", "DocTotal"]
    assert df["DocEntry"].tolist() == [o["DocEntry"] for o in expected]
    sent = [r for r in mock.STATE.requests if r["path"].endswith("/Orders")]
    assert len(sent) == 1 and "$filter=DocTotal gt 50000" in sent[0]["query"]


def test_a_read_follows_pages_until_every_row_is_in(server_url, mock):
    df = _client(server_url, page_size=50).execute_query("Orders?$select=DocEntry")
    assert sorted(df["DocEntry"]) == sorted(o["DocEntry"] for o in _orders(mock))
    pages = [r for r in mock.STATE.requests if r["path"].endswith("/Orders")]
    assert len(pages) == -(-len(_orders(mock)) // 50)
    assert all(r["prefer"] == "odata.maxpagesize=50" for r in pages)


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_paging_works_on_both_protocol_versions(server_url, mock, version):
    df = _client(server_url, api_version=version, page_size=100).execute_query("Invoices?$select=DocEntry")
    assert len(df) == len(mock.ROWS["Invoices"])
    assert not [c for c in df.columns if "odata" in c]


def test_top_stops_the_read_early(server_url, mock):
    df = _client(server_url, page_size=40).execute_query("Orders?$select=DocEntry&$top=90")
    assert len(df) == 90
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/Orders")]) == 3


def test_a_row_limit_from_the_caller_is_sent_as_top(client, mock):
    df = client.execute_query("Orders?$select=DocEntry", max_rows=7)
    assert len(df) == 7
    assert "$top=7" in next(r for r in mock.STATE.requests if r["path"].endswith("/Orders"))["query"]


def test_a_read_that_stops_at_the_row_cap_says_it_is_incomplete(client, mock, monkeypatch):
    monkeypatch.setattr(b1, "_DEFAULT_ROW_CAP", 30)
    df = client.execute_query("Orders?$select=DocEntry")
    assert len(df) == 30
    assert "not all the rows" in df.attrs["bow_notice"]


def test_a_large_plain_read_points_at_server_side_aggregation(client, mock):
    big = client.execute_query("Orders?$select=DocEntry,DocTotal")
    assert len(big) == len(_orders(mock)) and "$apply" in big.attrs["bow_notice"]
    assert "bow_notice" not in client.execute_query("Orders?$apply=aggregate(DocTotal with sum as T)").attrs


def test_a_complete_read_carries_no_incomplete_notice(client):
    df = client.execute_query("Warehouses")
    assert "bow_notice" not in df.attrs


def test_an_enum_matches_by_name_or_stored_value(client, mock):
    customers = sum(1 for p in mock.ROWS["BusinessPartners"] if p["CardType"] == "cCustomer")
    by_name = client.execute_query("BusinessPartners?$filter=CardType eq 'cCustomer'&$select=CardCode")
    by_value = client.execute_query("BusinessPartners?$filter=CardType eq 'C'&$select=CardCode")
    assert len(by_name) == len(by_value) == customers


def test_a_quote_inside_a_value_survives_the_url(client):
    df = client.execute_query("BusinessPartners?$filter=CardName eq 'O''Brien Trading'&$select=CardCode,CardName")
    assert df["CardName"].tolist() == ["O'Brien Trading"]


@pytest.mark.parametrize("value", ["A&B #1", "50% + tax"])
def test_url_structure_characters_in_a_value_reach_the_server_as_written(client, mock, value):
    client.execute_query(f"BusinessPartners?$filter=CardName eq '{value}'&$select=CardCode")
    sent = next(r for r in mock.STATE.requests if r["path"].endswith("/BusinessPartners"))
    assert f"CardName eq '{value}'" in sent["query"]


def test_a_single_object_is_one_row(client):
    df = client.execute_query("Items('A00001')?$select=ItemCode,ItemName")
    assert df["ItemCode"].tolist() == ["A00001"]


def test_a_count_is_one_number(client, mock):
    df = client.execute_query("Orders/$count?$filter=DocumentStatus eq 'bost_Open'")
    assert df["count"].tolist() == [sum(1 for o in _orders(mock) if o["DocumentStatus"] == "bost_Open")]


def test_an_inline_count_is_reported_beside_the_rows(server_url, mock):
    df = _client(server_url, api_version="v1").execute_query(
        "Orders?$select=DocEntry&$top=3&$inlinecount=allpages")
    assert len(df) == 3
    assert f"{len(_orders(mock))} rows match" in df.attrs["bow_notice"]


def test_a_nested_object_becomes_dotted_columns(client):
    df = client.execute_query("Orders?$select=DocEntry,AddressExtension&$top=3")
    assert {"AddressExtension.ShipToCity", "AddressExtension.ShipToCountry"} <= set(df.columns)


def test_one_selected_collection_is_flattened_to_a_row_per_entry(client, mock):
    df = client.execute_query("Orders?$select=DocEntry,DocumentLines&$top=4")
    expected = sum(len(o["DocumentLines"]) for o in _orders(mock)[:4])
    assert len(df) == expected
    assert "DocumentLines" not in df.columns and "ItemCode" in df.columns
    assert "flattened" in df.attrs["bow_notice"]


def test_a_collection_nobody_asked_for_never_multiplies_the_rows(client, mock):
    """`$top=2` is two objects, whatever they hold: a list is shown as its size."""
    df = client.execute_query("Orders?$top=2")
    assert len(df) == 2
    assert df["DocumentLines"].tolist() == [len(o["DocumentLines"]) for o in _orders(mock)[:2]]
    one = client.execute_query("JournalEntries?$top=3")
    assert len(one) == 3 and "nested list" in one.attrs["bow_notice"]


def test_a_pasted_service_layer_url_is_read_as_its_query(client, mock):
    df = client.execute_query(f"{client.service_root}/Warehouses?$select=WarehouseCode")
    assert len(df) == len(mock.ROWS["Warehouses"])
    assert len(client.execute_query("/b1s/v1/Warehouses?$top=1")) == 1


# ── aggregation on the server ───────────────────────────────────────────────

def test_grouping_and_aggregates_come_back_as_plain_columns(client, mock):
    df = client.execute_query("Orders?$apply=groupby((CardCode),aggregate(DocTotal with sum as Total,$count as N))")
    expected: dict = {}
    for o in _orders(mock):
        total, n = expected.get(o["CardCode"], (0.0, 0))
        expected[o["CardCode"]] = (total + o["DocTotal"], n + 1)
    assert set(df.columns) == {"CardCode", "Total", "N"}
    got = {r.CardCode: (r.Total, r.N) for r in df.itertuples()}
    assert set(got) == set(expected)
    for code, (total, n) in expected.items():
        assert got[code][1] == n and got[code][0] == pytest.approx(total, abs=0.01)


@pytest.mark.parametrize("method, fold", [
    ("sum", sum), ("min", min), ("max", max), ("average", lambda v: sum(v) / len(v)),
])
def test_each_aggregation_method(client, mock, method, fold):
    df = client.execute_query(f"Orders?$apply=aggregate(DocTotal with {method} as X)")
    assert df["X"].tolist() == [pytest.approx(fold([o["DocTotal"] for o in _orders(mock)]), abs=0.01)]


def test_a_filter_step_runs_before_the_grouping(client, mock):
    df = client.execute_query(
        "Orders?$apply=filter(DocumentStatus eq 'bost_Open')/groupby((U_Channel),aggregate($count as N))")
    expected: dict = {}
    for o in _orders(mock):
        if o["DocumentStatus"] == "bost_Open":
            expected[o["U_Channel"]] = expected.get(o["U_Channel"], 0) + 1
    assert dict(zip(df["U_Channel"], df["N"])) == expected


def test_an_aggregate_is_one_request_however_many_rows_it_covers(client, mock):
    client.execute_query("Invoices?$apply=aggregate(DocTotal with sum as Total)")
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/Invoices")]) == 1


# ── line tables ─────────────────────────────────────────────────────────────

def _lines(mock, entity_set="Orders"):
    return [(doc, line) for doc in mock.ROWS[entity_set] for line in doc["DocumentLines"]]


def test_a_line_table_is_one_row_per_line(client, mock):
    df = client.execute_query("Orders/DocumentLines?$select=ItemCode,Quantity")
    assert len(df) == len(_lines(mock))
    # The document's key always comes back, so a line can be traced to its order.
    assert list(df.columns) == ["ItemCode", "Quantity", "DocEntry"]


def test_document_and_line_conditions_are_both_applied_by_the_server(client, mock):
    df = client.execute_query(
        "Orders/DocumentLines?$select=ItemCode,Quantity,Orders/CardCode,Orders/DocDate"
        "&$filter=Orders/DocDate ge '2026-01-01' and Quantity gt 30")
    expected = [(doc, line) for doc, line in _lines(mock)
                if doc["DocDate"] >= "2026-01-01" and line["Quantity"] > 30]
    assert len(df) == len(expected) > 0
    assert set(df["CardCode"]) == {doc["CardCode"] for doc, _ in expected}
    posts = [r for r in mock.STATE.requests if r["path"].endswith("/QueryService_PostQuery")]
    assert len(posts) == 1
    assert posts[0]["body"]["QueryPath"] == "$crossjoin(Orders,Orders/DocumentLines)"
    option = posts[0]["body"]["QueryOption"]
    assert "Orders/DocEntry eq Orders/DocumentLines/DocEntry" in option
    assert "Orders/DocumentLines/Quantity gt 30" in option and "Orders/DocDate ge '2026-01-01'" in option
    # No order was read as a whole document to get its lines.
    assert not [r for r in mock.STATE.requests if r["path"].endswith("/Orders")]


def test_a_bare_name_the_line_lacks_is_read_as_a_document_column(client, mock):
    df = client.execute_query("Orders/DocumentLines?$select=ItemCode,CardCode&$filter=DocDate ge '2026-06-01'")
    expected = [(doc, line) for doc, line in _lines(mock) if doc["DocDate"] >= "2026-06-01"]
    assert len(df) == len(expected) and "CardCode" in df.columns


def test_a_literal_that_looks_like_a_column_is_not_rewritten(client, mock):
    client.execute_query("Orders/DocumentLines?$select=ItemCode&$filter=ItemCode eq 'Quantity' or ItemCode eq 'DocDate'")
    option = next(r for r in mock.STATE.requests if r["path"].endswith("/QueryService_PostQuery"))["body"]["QueryOption"]
    assert "eq 'Quantity'" in option and "eq 'DocDate'" in option


def test_a_document_column_sharing_a_line_columns_name_is_prefixed(client):
    # LineStatus is a line column; the order's own status is DocumentStatus,
    # but DocEntry exists on both sides and is the join key: returned once.
    df = client.execute_query("Orders/DocumentLines?$select=LineNum,Orders/DocEntry,Orders/DocNum&$top=5")
    assert list(df.columns).count("DocEntry") == 1 and "DocNum" in df.columns


def test_line_ordering_and_top_are_sent_to_the_server(client, mock):
    df = client.execute_query("Orders/DocumentLines?$select=ItemCode,LineTotal&$orderby=LineTotal desc&$top=5")
    best = sorted((line["LineTotal"] for _, line in _lines(mock)), reverse=True)[:5]
    assert df["LineTotal"].tolist() == best


def test_a_line_read_follows_the_query_services_pages(server_url, mock):
    df = _client(server_url, page_size=200).execute_query("Orders/DocumentLines?$select=ItemCode")
    assert len(df) == len(_lines(mock))
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/QueryService_PostQuery")]) > 1


def test_lines_are_aggregated_on_the_server(client, mock):
    df = client.execute_query(
        "Orders/DocumentLines?$apply=groupby((ItemCode),aggregate(Quantity with sum as Qty,$count as N))"
        "&$filter=Orders/DocDate ge '2026-01-01'")
    expected: dict = {}
    for doc, line in _lines(mock):
        if doc["DocDate"] >= "2026-01-01":
            qty, n = expected.get(line["ItemCode"], (0.0, 0))
            expected[line["ItemCode"]] = (qty + line["Quantity"], n + 1)
    assert {r.ItemCode: (r.Qty, r.N) for r in df.itertuples()} == expected
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/QueryService_PostQuery")]) == 1


def test_lines_can_be_grouped_by_a_document_column(client, mock):
    df = client.execute_query(
        "Invoices/DocumentLines?$apply=groupby((Invoices/CardCode),aggregate(LineTotal with sum as Revenue))")
    expected: dict = {}
    for doc, line in _lines(mock, "Invoices"):
        expected[doc["CardCode"]] = expected.get(doc["CardCode"], 0.0) + line["LineTotal"]
    got = dict(zip(df["CardCode"], df["Revenue"]))
    assert set(got) == set(expected)
    assert all(got[k] == pytest.approx(v, abs=0.01) for k, v in expected.items())


def test_a_name_that_is_no_column_of_the_line_table_is_refused_with_the_rule(client):
    with pytest.raises(QueryError) as e:
        client.execute_query("Orders/DocumentLines?$filter=Invoices/DocDate ge '2026-01-01'")
    assert "Orders/<column>" in str(e.value)


def test_a_collection_without_the_parents_key_is_read_through_its_parent(client, mock):
    df = client.execute_query(
        "BusinessPartners/BPAddresses?$select=AddressName,City,BusinessPartners/CardName"
        "&$filter=BusinessPartners/Country eq 'US'")
    expected = [(p, a) for p in mock.ROWS["BusinessPartners"] if p["Country"] == "US" for a in p["BPAddresses"]]
    assert len(df) == len(expected)
    assert {"AddressName", "City", "CardName", "CardCode"} == set(df.columns)
    sent = next(r for r in mock.STATE.requests if r["path"].endswith("/BusinessPartners"))
    assert "Country eq 'US'" in sent["query"] and "BPAddresses" in sent["query"]


# ── a server without the row-level query service ────────────────────────────

def test_lines_fall_back_to_their_parent_when_the_server_has_no_query_service(client, mock):
    mock.STATE.hana = False
    df = client.execute_query(
        "Orders/DocumentLines?$select=ItemCode,Quantity,Orders/CardCode&$filter=Orders/DocDate ge '2026-06-01'")
    expected = [(doc, line) for doc, line in _lines(mock) if doc["DocDate"] >= "2026-06-01"]
    assert len(df) == len(expected)
    assert {"ItemCode", "Quantity", "CardCode", "DocEntry"} == set(df.columns)
    assert "Read through Orders" in df.attrs["bow_notice"]


def test_the_missing_query_service_is_remembered(client, mock):
    mock.STATE.hana = False
    client.execute_query("Orders/DocumentLines?$select=ItemCode&$top=3")
    client.execute_query("Orders/DocumentLines?$select=ItemCode&$top=3")
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/QueryService_PostQuery")]) == 1


def test_the_fallback_orders_and_limits_the_flattened_lines(client, mock):
    mock.STATE.hana = False
    df = client.execute_query("Orders/DocumentLines?$select=ItemCode,LineTotal&$orderby=LineTotal desc&$top=5")
    best = sorted((line["LineTotal"] for _, line in _lines(mock)), reverse=True)[:5]
    assert df["LineTotal"].tolist() == best


@pytest.mark.parametrize("query, word", [
    ("Orders/DocumentLines?$filter=Quantity gt 30", "line columns"),
    ("Orders/DocumentLines?$apply=groupby((ItemCode),aggregate(Quantity with sum as Q))", "aggregate"),
])
def test_the_fallback_says_what_this_server_cannot_do(client, mock, query, word):
    mock.STATE.hana = False
    with pytest.raises(QueryError) as e:
        client.execute_query(query)
    assert word in str(e.value) and "pandas" in str(e.value)


def test_a_wrong_line_query_is_not_mistaken_for_a_missing_service(client, mock):
    with pytest.raises(SapBusinessOneError) as e:
        client.execute_query("Orders/DocumentLines?$select=NoSuchColumn")
    assert "NoSuchColumn" in str(e.value)
    assert not b1._SHARED.no_query_service


# ── cross-joins ─────────────────────────────────────────────────────────────

def test_a_cross_join_returns_columns_named_by_entity_set(client, mock):
    df = client.execute_query(
        "$crossjoin(Orders,BusinessPartners)?$expand=Orders($select=DocEntry,DocTotal),"
        "BusinessPartners($select=CardName,Country)"
        "&$filter=Orders/CardCode eq BusinessPartners/CardCode and Orders/DocTotal gt 80000")
    expected = [o for o in _orders(mock) if o["DocTotal"] > 80000]
    assert len(df) == len(expected)
    assert list(df.columns) == ["Orders.DocEntry", "Orders.DocTotal", "BusinessPartners.CardName",
                                "BusinessPartners.Country"]
    assert "<entity set>.<column>" in df.attrs["bow_notice"]


def test_a_cross_join_aggregates_on_the_server(client, mock):
    df = client.execute_query(
        "$crossjoin(Orders,BusinessPartners)?$apply=filter(Orders/CardCode eq BusinessPartners/CardCode)"
        "/groupby((BusinessPartners/Country),aggregate(Orders(DocTotal with sum as Total)))")
    country = {p["CardCode"]: p["Country"] for p in mock.ROWS["BusinessPartners"]}
    expected: dict = {}
    for o in _orders(mock):
        expected[country[o["CardCode"]]] = expected.get(country[o["CardCode"]], 0.0) + o["DocTotal"]
    got = dict(zip(df["BusinessPartners.Country"], df["Orders.Total"]))
    assert set(got) == set(expected)
    assert all(got[k] == pytest.approx(v, abs=0.01) for k, v in expected.items())


def test_an_aggregate_written_as_a_path_reaches_the_server_in_the_documented_form(client, mock):
    """`Orders/DocTotal with sum as T` reads the same as `Orders(DocTotal with
    sum as T)`, which is the only form the Service Layer documents."""
    df = client.execute_query(
        "$crossjoin(Orders,BusinessPartners)?$apply=filter(Orders/CardCode eq BusinessPartners/CardCode)"
        "/groupby((BusinessPartners/Country),aggregate(Orders/DocTotal with sum as Total,Orders/$count as N))")
    assert {"BusinessPartners.Country", "Orders.Total", "Orders.N"} == set(df.columns)
    assert df["Orders.N"].sum() == len(_orders(mock))
    sent = next(r for r in mock.STATE.requests if "crossjoin" in r["path"])
    assert "Orders(DocTotal with sum as Total)" in sent["query"]


def test_a_cross_join_over_lines_goes_through_the_query_service(client, mock):
    df = client.execute_query(
        "$crossjoin(Orders,Orders/DocumentLines)?$expand=Orders($select=DocNum),"
        "Orders/DocumentLines($select=ItemCode)&$filter=Orders/DocEntry eq Orders/DocumentLines/DocEntry"
        " and Orders/DocEntry le 3")
    assert list(df.columns) == ["Orders.DocNum", "DocumentLines.ItemCode"]
    assert [r["method"] for r in mock.STATE.requests if "QueryService" in r["path"]] == ["POST"]


@pytest.mark.parametrize("query", [
    "$crossjoin(Orders,BusinessPartners)",
    "$crossjoin(Orders,BusinessPartners)?$filter=Orders/CardCode eq BusinessPartners/CardCode",
    "$crossjoin(Orders)?$expand=Orders($select=DocEntry)",
])
def test_an_incomplete_cross_join_is_refused_before_it_is_sent(client, mock, query):
    with pytest.raises(QueryError):
        client.execute_query(query)
    assert not [r for r in mock.STATE.requests if "crossjoin" in r["path"]]


# ── refusals ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sql", ["SELECT * FROM ORDR", "with x as (select 1) select * from x"])
def test_sql_is_refused_with_an_odata_example(client, mock, sql):
    with pytest.raises(QueryError) as e:
        client.execute_query(sql)
    assert "OData" in str(e.value) and "$apply" in str(e.value)
    assert mock.STATE.requests == []


def test_an_unsupported_option_is_refused_before_a_request(client, mock):
    with pytest.raises(QueryError) as e:
        client.execute_query("Orders?$format=xml")
    assert "$format" in str(e.value)
    assert mock.STATE.requests == []


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_the_servers_reason_for_a_bad_query_is_passed_on(server_url, version):
    with pytest.raises(SapBusinessOneError) as e:
        _client(server_url, api_version=version).execute_query("Orders?$filter=NoSuchColumn eq 1")
    assert "NoSuchColumn" in str(e.value) and e.value.status == 400


def test_an_unknown_entity_set_says_names_are_case_sensitive(client):
    with pytest.raises(SapBusinessOneError) as e:
        client.execute_query("orders?$top=1")
    assert e.value.status == 404 and "case-sensitive" in str(e.value)


def test_a_slow_server_ends_the_query_with_advice_not_a_bare_timeout(server_url, mock, monkeypatch):
    client = _client(server_url, page_size=20)
    client.apply_query_timeout(30)
    # A clock on which every look is ten seconds later: a read of many small
    # pages is past its budget after a few of them.
    import itertools
    ticks = itertools.count(time.monotonic(), 10.0)
    monkeypatch.setattr(b1, "_clock", lambda: next(ticks))
    with pytest.raises(QueryError) as e:
        client.execute_query("Orders?$select=DocEntry")
    assert "$filter" in str(e.value) and "$apply" in str(e.value)


# ── each user sees what Business One lets them see ──────────────────────────

@pytest.mark.parametrize("query", [
    "JournalEntries?$top=1",
    "PurchaseOrders/DocumentLines?$top=1",
    "$crossjoin(PurchaseOrders,BusinessPartners)?$expand=PurchaseOrders($select=DocEntry),"
    "BusinessPartners($select=CardName)&$filter=PurchaseOrders/CardCode eq BusinessPartners/CardCode",
    "ChartOfAccounts/$count",
])
def test_an_object_the_user_may_not_open_is_denied_on_every_route(server_url, query):
    assert len(_client(server_url, "manager").execute_query(query)) >= 1
    with pytest.raises(SapBusinessOneError) as e:
        _client(server_url, "sales").execute_query(query)
    assert e.value.status == 403 and "authorization" in str(e.value)


def test_a_denied_user_keeps_what_they_may_open(server_url, mock):
    df = _client(server_url, "sales").execute_query("Orders?$select=DocEntry&$top=5")
    assert len(df) == 5


# ── sign-in through an identity provider ────────────────────────────────────

def _technical(server_url, mock, **kw):
    return SapBusinessOneClient(server_url=server_url, company_db=COMPANY, sld_url=server_url,
                                client_id=mock.DAEMON_CLIENT["client_id"],
                                client_secret=mock.DAEMON_CLIENT["client_secret"], **kw)


def _user_token(mock, subject):
    account = mock.IDP_USERS[subject]
    return mock._issue(subject, account["b1_user"], account["companies"], refresh=True)["access_token"]


def _delegated(server_url, mock, subject, **kw):
    return SapBusinessOneClient(server_url=server_url, company_db=COMPANY, sld_url=server_url,
                                access_token=_user_token(mock, subject), **kw)


def test_a_technical_user_connects_with_a_token_and_the_company_id(server_url, mock):
    client = _technical(server_url, mock)
    assert client.test_connection()["success"] is True
    df = client.execute_query("JournalEntries?$select=JdtNum&$top=3")
    assert len(df) == 3
    assert mock.STATE.logins == 0  # no Business One password sign-in at all
    read = next(r for r in mock.STATE.requests if r["path"].endswith("/JournalEntries"))
    assert read["user"] == mock.DAEMON_CLIENT["b1_user"]


def test_a_technical_users_token_is_reused_until_it_expires(server_url, mock):
    for _ in range(3):
        _technical(server_url, mock).execute_query("Warehouses")
    assert mock.STATE.token_grants == ["client_credentials"]
    mock.STATE.tokens.clear()  # the token expired on the server
    assert len(_technical(server_url, mock).execute_query("Warehouses")) == len(mock.ROWS["Warehouses"])
    assert mock.STATE.token_grants == ["client_credentials"] * 2


def test_a_wrong_technical_user_secret_is_named_as_such(server_url, mock):
    client = SapBusinessOneClient(server_url=server_url, company_db=COMPANY, sld_url=server_url,
                                  client_id=mock.DAEMON_CLIENT["client_id"], client_secret="nope")
    result = client.test_connection()
    assert result["success"] is False and "technical user" in result["message"]


def test_a_members_token_runs_queries_as_that_member(server_url, mock):
    as_sales = _delegated(server_url, mock, "dana@example.com")
    assert len(as_sales.execute_query("Orders?$select=DocEntry&$top=2")) == 2
    with pytest.raises(SapBusinessOneError) as e:
        as_sales.execute_query("JournalEntries?$top=1")
    assert e.value.status == 403
    as_manager = _delegated(server_url, mock, "omar@example.com")
    assert len(as_manager.execute_query("JournalEntries?$top=1")) == 1
    sent = [r for r in mock.STATE.requests if r["path"].endswith("/JournalEntries")]
    assert [r["user"] for r in sent] == ["sales", "manager"]


def test_a_member_not_bound_to_the_company_is_told_which_companies_they_have(server_url, mock):
    with pytest.raises(SapBusinessOneError) as e:
        _delegated(server_url, mock, "nocompany@example.com").execute_query("Orders?$top=1")
    assert COMPANY in str(e.value) and "bound" in str(e.value)


def test_a_spent_member_token_asks_for_a_new_sign_in(server_url, mock):
    client = _delegated(server_url, mock, "dana@example.com")
    client.execute_query("Warehouses")
    mock.STATE.tokens.clear()
    b1.reset_shared_state()
    with pytest.raises(SapBusinessOneError) as e:
        client.execute_query("Warehouses")
    assert e.value.status == 401 and "Sign in" in str(e.value)


def test_token_sign_in_without_an_sld_address_says_what_is_missing(server_url, mock):
    client = SapBusinessOneClient(server_url=server_url, company_db=COMPANY,
                                  access_token=_user_token(mock, "dana@example.com"))
    result = client.test_connection()
    assert result["success"] is False and "System Landscape Directory" in result["message"]


def test_the_company_id_is_looked_up_once_per_token(server_url, mock):
    client = _delegated(server_url, mock, "dana@example.com")
    for _ in range(3):
        client.execute_query("Warehouses")
    assert len([r for r in mock.STATE.requests if r["path"].endswith("/CurrentUserInfo")]) == 1


def test_sign_in_requests_are_told_apart_from_row_reads(server_url, mock):
    client = _technical(server_url, mock)
    client.execute_query("Warehouses")  # discovers the authentication server
    root, sld = client.service_root, client.sld_root
    token_url = f"{server_url}{mock.REALM}/protocol/openid-connect/token"
    for method, url in [("POST", f"{root}/Login"), ("POST", f"{root}/Logout"), ("POST", token_url),
                        ("GET", f"{sld}/CurrentUserInfo?IncludeB1UserBinding=true"),
                        ("GET", f"{sld}/GetOpenIDConnectProvider")]:
        assert client.is_auth_request(method, url), (method, url)
    for method, url in [("GET", f"{root}/Orders?$top=1"), ("POST", f"{root}/QueryService_PostQuery"),
                        ("GET", f"{root}/Login"), ("GET", f"{root}/$metadata")]:
        assert not client.is_auth_request(method, url), (method, url)


# ── through the code executor: what the identity check reads ────────────────
#
# An agent whose queries must be restricted to the asking member's own value
# has every request the client sends read for that value. Signing in is part
# of the same call, and must not be read as a row request with no filter.

def _identity_error(queries, value):
    return verify_identity_binds_in_queries(queries, {"me": value}, IDENTITY_ME)


def test_a_filter_on_the_members_value_binds_even_when_the_call_signs_in_first(mode, client, mock):
    queries, _, error = _run_capturing(
        client, "return ds_clients['c'].execute_query(\"Orders?$filter=CardCode eq 'C0001'&$select=DocEntry\")")
    assert error is None
    assert mock.STATE.logins == 1  # the sign-in happened inside this call
    assert _identity_error(queries, "C0001") is None


def test_a_read_with_no_filter_fails_the_identity_check(mode, client):
    queries, _, error = _run_capturing(client, "return ds_clients['c'].execute_query('Orders?$select=DocEntry&$top=3')")
    assert error is None
    assert _identity_error(queries, "C0001") is not None


def test_token_sign_in_lookups_are_not_read_as_row_requests(mode, server_url, mock):
    client = _delegated(server_url, mock, "dana@example.com")
    queries, _, error = _run_capturing(
        client, "return ds_clients['c'].execute_query(\"Orders?$filter=CardCode eq 'C0001'&$select=DocEntry\")")
    assert error is None
    assert [r for r in mock.STATE.requests if r["path"].endswith("/CurrentUserInfo")]
    assert _identity_error(queries, "C0001") is None


def test_a_query_whose_conditions_travel_in_a_request_body_does_not_bind(mode, client):
    """A line table's conditions are posted to the query service, where the
    check cannot read them: it must refuse, not assume."""
    queries, _, error = _run_capturing(
        client, "return ds_clients['c'].execute_query(\"Orders/DocumentLines?$filter=Orders/CardCode eq 'C0001'&$top=3\")")
    assert error is None
    assert _identity_error(queries, "C0001") is not None


# ── TLS ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def tls_url(mock, tmp_path, monkeypatch):
    """The mock over HTTPS with a certificate no trust store knows."""
    from tests.unit.test_confluence_dc_client import _clear_proxy_env, _self_signed_cert
    cert_path, key_path = _self_signed_cert(tmp_path)
    server, thread, port = _serve(mock.app, ssl_certfile=str(cert_path), ssl_keyfile=str(key_path))
    _clear_proxy_env(monkeypatch)
    yield f"https://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_an_untrusted_certificate_is_refused_by_default(tls_url):
    result = _client(tls_url).test_connection()
    assert result["success"] is False
    assert "certificate" in result["message"].lower() and "Verify SSL" in result["message"]


@pytest.mark.parametrize("ca_bundle", [False, True], ids=["no-bundle", "with-REQUESTS_CA_BUNDLE"])
def test_verify_ssl_off_accepts_an_untrusted_certificate(tls_url, monkeypatch, ca_bundle):
    # A deployment CA bundle in the environment must not silently re-enable verification.
    import certifi
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        if ca_bundle:
            monkeypatch.setenv(name, certifi.where())
        else:
            monkeypatch.delenv(name, raising=False)
    with pytest.warns(Warning):
        client = _client(tls_url, verify_ssl=False)
        assert client.test_connection()["success"] is True
        assert len(client.execute_query("Warehouses?$top=2")) == 2


@pytest.mark.parametrize("raw", [False, "false", "0"])
def test_verify_ssl_reads_form_values(raw):
    assert SapBusinessOneClient(server_url="https://h:50000", company_db="X", verify_ssl=raw).verify_ssl is False


def test_verify_ssl_is_on_unless_switched_off_in_the_form():
    cfg = REGISTRY["sap_business_one"].config_schema
    assert cfg(server_url="https://h:50000", company_db="X").verify_ssl is True
    assert SapBusinessOneClient(server_url="https://h:50000", company_db="X").verify_ssl is True


# ── registry and guidance ───────────────────────────────────────────────────

def test_the_registry_offers_shared_and_per_user_sign_in():
    entry = REGISTRY["sap_business_one"]
    variants = entry.credentials_auth.by_auth
    assert set(variants["userpass"].scopes) == {"system", "user"}
    assert variants["technical_user"].scopes == ["system"]
    assert variants["oauth"].scopes == ["user"]
    assert entry.client_path.endswith("SapBusinessOneClient")


def test_the_query_guide_reaches_the_code_writer(client):
    text = client.description
    assert COMPANY in text
    for word in ("$apply", "$crossjoin", "Orders/DocumentLines", "NOT a SQL"):
        assert word in text


def test_results_are_frames(client):
    assert isinstance(client.execute_query("Warehouses"), pd.DataFrame)
