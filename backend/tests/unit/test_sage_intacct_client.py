"""Sage Intacct connector, driven end-to-end against the mock Intacct company.

Intacct sandboxes need a Sage developer licence, so
`tools/sage_intacct/mock_server.py` stands in at the protocol level for both
API generations — the REST query service (OAuth, `core/models`, `core/model`,
`core/query`) and the XML gateway (sender credentials, `getAPISession`,
`inspect`, `lookup`, `query`) — served over real HTTP in a background thread.
The same JSON query spec must give the same answer on both transports.
"""
import inspect
import socket
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest
import uvicorn

from app.data_sources.clients.sage_intacct_client import SageIntacctClient
from tests.unit.test_query_params import mode  # noqa: F401  (fixture)

TOOLS = Path(__file__).resolve().parents[3] / "tools" / "sage_intacct"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mock():
    """The mock module, loaded under its own name (other suites have a
    `mock_server` module too)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("sage_intacct_mock_server", TOOLS / "mock_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def base_url(mock):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(mock.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        pytest.fail("mock Sage Intacct server did not start")
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _fresh(mock):
    mock.reset()
    yield
    mock.reset()


def _urls(base_url):
    return {"api_url": f"{base_url}/ia/api/v1", "xml_gateway_url": f"{base_url}/ia/xml/xmlgw.phtml"}


def _rest(base_url, **kw):
    return SageIntacctClient(company_id="ACME-DEMO", client_id="bow-intacct", client_secret="intacct-secret",
                             user_id="bow_ws", **_urls(base_url), **kw)


def _xml(base_url, **kw):
    return SageIntacctClient(company_id="ACME-DEMO", sender_id="bow_sender", sender_password="sender-pw",
                             user_id="bow_ws", user_password="ws-password", **_urls(base_url), **kw)


@pytest.fixture
def rest(base_url):
    return _rest(base_url)


@pytest.fixture
def xml(base_url):
    return _xml(base_url)


# Bills paid or part-paid since June, by the same spec on each transport.
REST_BILLS = {"object": "accounts-payable/bill",
              "fields": ["id", "vendor.name", "postingDate", "totalTxnAmount", "state"],
              "filters": [{"$gte": {"postingDate": "2026-06-01"}}, {"$in": {"state": ["paid", "partiallyPaid"]}}],
              "filterExpression": "1 and 2", "orderBy": [{"totalTxnAmount": "desc"}]}
XML_BILLS = {"object": "APBILL", "fields": ["RECORDID", "VENDORNAME", "WHENPOSTED", "TOTALENTERED", "STATE"],
             "filters": [{"$gte": {"WHENPOSTED": "2026-06-01"}}, {"$in": {"STATE": ["paid", "partiallyPaid"]}}],
             "filterExpression": "1 and 2", "orderBy": [{"TOTALENTERED": "desc"}]}


# ── connection and auth ────────────────────────────────────────────────────

@pytest.mark.parametrize("make", [_rest, _xml])
def test_each_transport_connects(base_url, make):
    result = make(base_url).test_connection()
    assert result["success"] is True and "ACME-DEMO" in result["message"]


@pytest.mark.parametrize("override", [{"client_secret": "nope"}, {"user_id": "someone_else"}])
def test_rest_credential_problems_fail_the_test(base_url, override):
    kw = dict(company_id="ACME-DEMO", client_id="bow-intacct", client_secret="intacct-secret", user_id="bow_ws")
    kw.update(override)
    result = SageIntacctClient(**kw, **_urls(base_url)).test_connection()
    assert result["success"] is False and "token request failed" in result["message"]


def test_an_unauthorised_sender_is_told_apart_from_a_bad_user_password(base_url):
    sender = SageIntacctClient(company_id="ACME-DEMO", sender_id="someone", sender_password="x",
                               user_id="bow_ws", user_password="ws-password", **_urls(base_url)).test_connection()
    user = SageIntacctClient(company_id="ACME-DEMO", sender_id="bow_sender", sender_password="sender-pw",
                             user_id="bow_ws", user_password="wrong", **_urls(base_url)).test_connection()
    assert sender["success"] is False and "sender" in sender["message"].lower()
    assert user["success"] is False and "sign-in failed" in user["message"]


def test_no_credentials_is_reported_not_raised(base_url):
    result = SageIntacctClient(company_id="ACME-DEMO", **_urls(base_url)).test_connection()
    assert result["success"] is False and "credentials" in result["message"]


def test_a_non_http_api_url_is_refused():
    with pytest.raises(ValueError):
        SageIntacctClient(company_id="X", api_url="javascript:alert(1)")


def test_an_expired_rest_token_is_renewed_once(rest, mock):
    rest.execute_query({"object": "company-config/entity", "fields": ["id"]})
    mock._tokens.clear()
    assert len(rest.execute_query({"object": "company-config/entity", "fields": ["id"]})) == 2


def test_an_expired_xml_session_signs_in_again(xml, mock):
    xml.execute_query({"object": "LOCATIONENTITY", "fields": ["LOCATIONID"]})
    mock._sessions.clear()
    assert len(xml.execute_query({"object": "LOCATIONENTITY", "fields": ["LOCATIONID"]})) == 2


@pytest.mark.parametrize("faults", [["429"], ["cf503"], ["cf503", "429"]])
def test_throttling_and_cloudflare_challenges_are_retried(rest, mock, faults):
    rest.execute_query({"object": "company-config/entity", "fields": ["id"]})
    mock.FAULTS.extend(faults)
    assert len(rest.execute_query({"object": "accounts-payable/vendor", "fields": ["id"]})) == 8


def test_persistent_throttling_ends_in_an_actionable_error(rest, mock, monkeypatch):
    import app.data_sources.clients.sage_intacct_client as module

    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    rest.execute_query({"object": "company-config/entity", "fields": ["id"]})
    mock.FAULTS.extend(["429"] * 10)
    with pytest.raises(RuntimeError, match="throttling"):
        rest.execute_query({"object": "accounts-payable/vendor", "fields": ["id"]})


def test_requests_never_exceed_the_configured_concurrency(base_url, mock, monkeypatch):
    """The company caps concurrent requests; parallel queries from one
    connection must queue client-side instead of tripping it."""
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(mock, "MAX_CONCURRENT", 2)
    spec = {"object": "accounts-payable/bill", "fields": ["id"], "limit": 40}
    with ThreadPoolExecutor(max_workers=8) as pool:
        frames = list(pool.map(lambda _: _rest(base_url, max_concurrent=2, page_size=5).execute_query(spec),
                               range(8)))
    assert all(len(f) == 40 for f in frames)
    assert mock.THROTTLED == 0


# ── catalog ────────────────────────────────────────────────────────────────

def test_rest_catalog_flattens_references_and_groups_into_dotted_columns(rest):
    tables = {t.name: t for t in rest.get_schemas()}
    assert {"accounts-payable/bill", "general-ledger/journal-entry-line", "company-config/entity"} <= set(tables)
    bill = tables["accounts-payable/bill"]
    cols = {c.name: c for c in bill.columns}
    assert {"vendor.name", "vendor.key", "currency.txnCurrency"} <= set(cols)
    assert cols["postingDate"].dtype == "date" and cols["totalTxnAmount"].dtype == "decimal"
    assert "paid" in cols["state"].description
    assert [pk.name for pk in bill.pks] == ["key"]
    assert ("vendor.key", "accounts-payable/vendor") in {(f.column.name, f.references_name) for f in bill.fks}
    assert bill.metadata_json["sage_intacct"]["title"] == "AP bill"
    journal = {c.name for c in tables["general-ledger/journal-entry"].columns}
    assert "audit.createdDateTime" in journal


def test_xml_catalog_uses_lookup_fields_and_relationships(xml):
    tables = {t.name: t for t in xml.get_schemas()}
    bill = tables["APBILL"]
    cols = {c.name: c for c in bill.columns}
    assert cols["WHENPOSTED"].dtype == "date" and cols["TOTALENTERED"].dtype == "currency"
    assert [pk.name for pk in bill.pks] == ["RECORDNO"]
    fks = {(f.column.name, f.references_name, f.references_column.name) for f in bill.fks}
    assert ("VENDORKEY", "VENDOR", "RECORDNO") in fks
    line_fks = {(f.column.name, f.references_name, f.references_column.name) for f in tables["GLENTRY"].fks}
    assert ("ACCOUNTNO", "GLACCOUNT", "ACCOUNTNO") in line_fks


@pytest.mark.parametrize("make,objects,expected", [
    (_rest, "accounts-payable/vendor, company-config/department", {"accounts-payable/vendor", "company-config/department"}),
    (_xml, "VENDOR\nDEPARTMENT", {"VENDOR", "DEPARTMENT"}),
])
def test_catalog_is_limited_to_the_configured_objects(base_url, make, objects, expected):
    assert {t.name for t in make(base_url, objects=objects).get_schemas()} == expected


def test_rest_falls_back_to_the_default_objects_when_listing_is_unavailable(rest, mock, monkeypatch):
    from fastapi.responses import JSONResponse

    for route in mock.app.router.routes:
        if getattr(route, "path", "") == "/ia/api/v1/services/core/models":
            monkeypatch.setattr(route, "endpoint", lambda request: JSONResponse({}, status_code=404))
            monkeypatch.setattr(route.dependant, "call", lambda request: JSONResponse({}, status_code=404))
    names = {t.name for t in rest.get_schemas()}
    assert "accounts-payable/bill" in names


def test_an_object_the_role_cannot_read_does_not_sink_the_catalog(base_url):
    tables = _rest(base_url, objects="accounts-payable/vendor, no-such/object").get_schemas()
    assert [t.name for t in tables] == ["accounts-payable/vendor"]


def test_catalog_titles_render_for_the_agent(rest):
    from app.ai.context.sections.tables_schema_section import TablesSchemaContext
    from app.schemas.data_source_schema import DataSourceSummarySchema

    tables = rest.get_schemas()
    ctx = TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="1", name="Intacct", type="sage_intacct"), tables=tables)])
    assert 'title="AP bill"' in ctx.render_combined(top_k_per_ds=len(tables), index_limit=200)


# ── queries ────────────────────────────────────────────────────────────────

def test_both_transports_answer_the_same_spec_with_the_same_rows(rest, xml):
    r = rest.execute_query(REST_BILLS)
    x = xml.execute_query(XML_BILLS)
    assert len(r) == len(x) > 0
    assert list(r["id"]) == list(x["RECORDID"])
    assert list(r["totalTxnAmount"]) == list(x["TOTALENTERED"])
    assert r["totalTxnAmount"].is_monotonic_decreasing
    assert (r["postingDate"] >= pd.Timestamp("2026-06-01")).all()
    for df, date_col, amount in ((r, "postingDate", "totalTxnAmount"), (x, "WHENPOSTED", "TOTALENTERED")):
        assert pd.api.types.is_datetime64_any_dtype(df[date_col])
        assert pd.api.types.is_float_dtype(df[amount])


@pytest.mark.parametrize("expression", ["1 and (2 or 3)", "(1 and 2) or 3", "or"])
def test_numbered_filter_expressions_mean_the_same_on_both_transports(rest, xml, expression):
    rest_spec = {"object": "accounts-payable/bill", "fields": ["id"],
                 "filters": [{"$gte": {"postingDate": "2026-06-01"}}, {"$eq": {"state": "paid"}},
                             {"$contains": {"vendor.name": "cloud"}}], "filterExpression": expression}
    xml_spec = {"object": "APBILL", "fields": ["RECORDID"],
                "filters": [{"$gte": {"WHENPOSTED": "2026-06-01"}}, {"$eq": {"STATE": "paid"}},
                            {"$contains": {"VENDORNAME": "cloud"}}], "filterExpression": expression}
    assert sorted(rest.execute_query(rest_spec)["id"]) == sorted(xml.execute_query(xml_spec)["RECORDID"])


@pytest.mark.parametrize("make,spec,field", [
    (_rest, {"object": "accounts-payable/bill", "fields": ["id"]}, "id"),
    (_xml, {"object": "APBILL", "fields": ["RECORDID"]}, "RECORDID"),
])
def test_queries_page_through_every_matching_record(base_url, mock, make, spec, field):
    df = make(base_url, page_size=7).execute_query(spec)
    assert len(df) == len(mock.DATA["accounts-payable/bill"]) and df[field].is_unique


def test_a_single_record_xml_result_is_one_row(xml):
    df = xml.execute_query({"object": "GLACCOUNT", "fields": ["ACCOUNTNO", "TITLE"],
                            "filters": [{"$eq": {"ACCOUNTNO": "4000"}}]})
    assert df.to_dict("records") == [{"ACCOUNTNO": "4000", "TITLE": "Revenue"}]


def test_limit_caps_rows_and_says_how_many_matched(rest, mock):
    df = rest.execute_query({"object": "accounts-payable/bill", "fields": ["id"], "limit": 10})
    assert len(df) == 10
    assert str(len(mock.DATA["accounts-payable/bill"])) in df.attrs["bow_notice"]


def test_an_entity_scopes_every_read(base_url, mock):
    uk_rows = [b for b in mock.DATA["accounts-payable/bill"] if b["entity.id"] == "UK"]
    for client, spec in ((_rest(base_url, entity_id="UK"), {"object": "accounts-payable/bill", "fields": ["id"]}),
                         (_xml(base_url, entity_id="UK"), {"object": "APBILL", "fields": ["RECORDID"]})):
        assert len(client.execute_query(spec)) == len(uk_rows)


def test_server_errors_name_the_bad_field(rest, xml):
    with pytest.raises(RuntimeError, match="amountt"):
        rest.execute_query({"object": "accounts-payable/bill", "fields": ["amountt"]})
    with pytest.raises(RuntimeError, match="AMOUNTT"):
        xml.execute_query({"object": "APBILL", "fields": ["AMOUNTT"]})


@pytest.mark.parametrize("spec", [
    "SELECT * FROM APBILL",
    {"fields": ["id"]},
    {"object": "accounts-payable/bill"},
    {"object": "accounts-payable/bill", "fields": ["id"], "filters": [{"$regex": {"id": "x"}}]},
    {"object": "accounts-payable/bill", "fields": ["id"], "orderBy": ["id"]},
])
def test_malformed_specs_are_refused_before_any_request(rest, mock, spec):
    with pytest.raises(RuntimeError):
        rest.execute_query(spec)
    assert not [p for m, p in mock.REQUEST_LOG if "core/query" in p]


@pytest.mark.parametrize("make,obj", [(_rest, "general-ledger/journal-entry-line"), (_xml, "GLENTRY")])
def test_general_ledger_lines_must_be_filtered(base_url, make, obj):
    client = make(base_url)
    with pytest.raises(RuntimeError, match="filter"):
        client.execute_query({"object": obj, "fields": ["key" if obj.startswith("general") else "RECORDNO"]})


def test_a_filtered_general_ledger_read_is_allowed(rest):
    df = rest.execute_query({"object": "general-ledger/journal-entry-line",
                             "fields": ["glAccount.name", "txnType", "txnAmount"],
                             "filters": [{"$between": {"postingDate": ["2026-03-01", "2026-03-31"]}}]})
    assert len(df) > 0 and set(df["txnType"]) <= {"debit", "credit"}


def test_a_signed_in_user_queries_over_rest_with_their_token(base_url, mock):
    from fastapi.testclient import TestClient

    http = TestClient(mock.app)
    loc = http.get("/ia/api/v1/oauth2/authorize", params={"client_id": "bow-intacct", "redirect_uri": "http://cb/x"},
                   follow_redirects=False).headers["location"]
    code = loc.split("code=")[1].split("&")[0]
    token = http.post("/ia/api/v1/oauth2/token", data={"grant_type": "authorization_code", "code": code,
                                                       "client_id": "bow-intacct",
                                                       "client_secret": "intacct-secret"}).json()["access_token"]
    user = SageIntacctClient(company_id="ACME-DEMO", access_token=token, **_urls(base_url))
    assert user.transport == "rest"
    assert len(user.execute_query({"object": "accounts-payable/vendor", "fields": ["id", "name"]})) == 8


def test_a_spec_runs_through_the_code_sandbox(rest, mode):
    from tests.unit.test_query_params import _run_capturing

    _q, _t, error = _run_capturing(
        rest, "return ds_clients['c'].execute_query({'object': 'accounts-payable/vendor', 'fields': ['id']})")
    assert error is None


def test_params_with_a_spec_are_refused_in_the_code_sandbox(rest, mode):
    """A JSON spec has no placeholder grammar: params beside it are refused
    rather than spliced into the document."""
    from tests.unit.test_query_params import _run_capturing

    _q, _t, error = _run_capturing(
        rest, "return ds_clients['c'].execute_query('{\"object\": \"accounts-payable/vendor\", "
              "\"fields\": [\"id\"], \"filters\": [{\"$eq\": {\"id\": \":v\"}}]}', params={'v': 'V101'})")
    assert error is not None


# ── wiring ────────────────────────────────────────────────────────────────

def test_every_config_and_credential_field_reaches_the_client():
    from app.schemas.data_source_registry import REGISTRY

    entry = REGISTRY["sage_intacct"]
    params = set(inspect.signature(SageIntacctClient.__init__).parameters)
    for schema in [entry.config_schema] + [v.schema for v in entry.credentials_auth.by_auth.values()]:
        for name in schema.model_fields:
            if not name.startswith("oauth_"):
                assert name in params, (schema.__name__, name)


def test_sign_in_params_point_at_the_rest_authorization_server():
    from unittest.mock import MagicMock
    from app.services.connection_oauth_service import get_oauth_params

    conn = MagicMock(id="c1", type="sage_intacct")
    conn.decrypt_credentials.return_value = {"client_id": "app", "client_secret": "sec", "user_id": "ws"}
    conn.config = {"company_id": "ACME"}
    params = get_oauth_params(conn)
    assert params["authorize_url"] == "https://api.intacct.com/ia/api/v1/oauth2/authorize"
    assert params["token_url"] == "https://api.intacct.com/ia/api/v1/oauth2/token"
    assert params["client_id"] == "app" and "offline_access" in params["scopes"]

    conn.decrypt_credentials.return_value = {"sender_id": "s", "sender_password": "p"}
    with pytest.raises(ValueError):
        get_oauth_params(conn)


def test_an_oauth_client_makes_sign_in_the_default_member_mode():
    from app.services.connection_service import default_user_auth_modes

    assert default_user_auth_modes("sage_intacct", {}, {"client_id": "app"}) == ["oauth"]
    assert default_user_auth_modes("sage_intacct", {}, {"sender_id": "s"}) is None
