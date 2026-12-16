"""Workday connector, driven end-to-end against the mock Workday tenant.

Workday has no public sandbox, so `tools/workday/mock_server.py` stands in at
the protocol level — token endpoint (refresh-token, JWT-bearer and
authorization-code grants), WQL catalog and data endpoints, and RaaS reports
with their XSDs — served here over real HTTP in a background thread. The
client is exercised exactly as production builds it, through the parts that
only break on the wire: token exchange and refresh, paging, instance-field
shapes, XSD typing, error bodies and throttling.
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

from app.data_sources.clients.workday_client import WorkdayClient
from tests.unit.test_query_params import mode  # noqa: F401  (fixture)

TOOLS = Path(__file__).resolve().parents[3] / "tools" / "workday"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mock():
    """The mock module, loaded under its own name (other suites have a
    `mock_server` module too)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("workday_mock_server", TOOLS / "mock_server.py")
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
        pytest.fail("mock Workday server did not start")
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _fresh(mock):
    mock.reset()
    yield
    mock.reset()


def _reports(base_url):
    return (f"{base_url}/ccx/service/customreport2/acme/lmcneil/Headcount_by_Org\n"
            "lmcneil/Compensation_Summary?Effective_as_of_Date=2026-01-01")


@pytest.fixture
def client(base_url):
    return WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                         refresh_token="RT-ISU-BOW", raas_reports=_reports(base_url))


@pytest.fixture
def isu_client(base_url):
    return WorkdayClient(host=base_url, tenant="acme", username="ISU_BOW", password="isu-password",
                         raas_reports=_reports(base_url))


# ── connection and auth ────────────────────────────────────────────────────

def test_refresh_token_connection_reaches_wql_and_reports(client):
    result = client.test_connection()
    assert result["success"] is True
    assert "WQL" in result["message"] and "Headcount_by_Org" in result["message"]


@pytest.mark.parametrize("field,value", [("client_secret", "wrong"), ("refresh_token", "RT-REVOKED")])
def test_bad_oauth_credentials_fail_the_test_with_the_token_error(base_url, field, value):
    kwargs = dict(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                  refresh_token="RT-ISU-BOW")
    kwargs[field] = value
    result = WorkdayClient(**kwargs).test_connection()
    assert result["success"] is False
    assert "token request failed" in result["message"]


def test_wrong_tenant_is_reported_as_a_host_or_tenant_problem(base_url):
    result = WorkdayClient(host=base_url, tenant="nope", client_id="bow-client", client_secret="bow-secret",
                           refresh_token="RT-ISU-BOW").test_connection()
    assert result["success"] is False and "tenant" in result["message"].lower()


@pytest.mark.parametrize("pasted,tenant", [
    ("{base}/ccx/api/v1/acme", "acme"),
    ("{base}/api/wql/v1/acme", "acme"),
    ("{base}/ccx/oauth2/acme/token", "acme"),
    ("{base}/ccx/service/customreport2/acme/lmcneil/Headcount_by_Org", "acme"),
])
def test_a_pasted_endpoint_url_yields_host_and_tenant(base_url, pasted, tenant):
    c = WorkdayClient(host=pasted.format(base=base_url), client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW")
    assert c.tenant == tenant and c.base_url == base_url
    assert c.test_connection()["success"] is True


def test_a_bare_host_defaults_to_https():
    c = WorkdayClient(host="wd2-impl-services1.workday.com", tenant="acme_impl1")
    assert c.base_url == "https://wd2-impl-services1.workday.com"
    assert c.wql_base == "https://wd2-impl-services1.workday.com/api/wql/v1/acme_impl1"


def test_missing_tenant_is_refused_at_construction():
    with pytest.raises(ValueError):
        WorkdayClient(host="wd5-services1.workday.com")


def test_jwt_bearer_grant_signs_an_assertion_the_tenant_accepts(base_url, mock):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
    mock.JWT_PUBLIC_KEYS["bow-client"] = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    try:
        good = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", isu_username="ISU_BOW",
                             private_key=private_pem)
        assert good.auth_mode == "jwt_bearer"
        assert good.test_connection()["success"] is True
        assert len(good.execute_query("SELECT fullName FROM allWorkers LIMIT 3")) == 3

        other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        bad = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", isu_username="ISU_BOW",
                            private_key=other)
        assert bad.test_connection()["success"] is False
    finally:
        mock.JWT_PUBLIC_KEYS.clear()


def test_isu_basic_reaches_reports_but_not_wql(isu_client):
    assert isu_client.test_connection()["success"] is True
    assert len(isu_client.execute_query('{"report": "report/Headcount_by_Org"}')) > 0
    with pytest.raises(RuntimeError, match="OAuth"):
        isu_client.execute_query("SELECT fullName FROM allWorkers")


def test_isu_basic_without_reports_fails_the_test_and_says_why(base_url):
    result = WorkdayClient(host=base_url, tenant="acme", username="ISU_BOW", password="isu-password").test_connection()
    assert result["success"] is False and "RaaS" in result["message"]


def test_an_api_client_without_the_system_scope_falls_back_to_reports(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-NO-SYSTEM", raas_reports=_reports(base_url))
    result = c.test_connection()
    assert result["success"] is True and "WQL unavailable" in result["message"]
    with pytest.raises(RuntimeError, match="403"):
        c.execute_query("SELECT fullName FROM allWorkers")


def test_an_expired_access_token_is_refreshed_once_and_the_query_succeeds(client, mock):
    client.execute_query("SELECT fullName FROM allWorkers LIMIT 1")
    mock._tokens.clear()            # Workday revoked / expired the access token
    df = client.execute_query("SELECT fullName FROM allWorkers LIMIT 2")
    assert len(df) == 2
    token_calls = [p for m, p in mock.REQUEST_LOG if p.endswith("/token")]
    assert len(token_calls) == 2


def test_a_rotated_refresh_token_is_used_and_flagged(client, mock, monkeypatch):
    monkeypatch.setattr(mock, "ROTATE_REFRESH_TOKENS", True)
    result = client.test_connection()
    assert result["success"] is True and "Non-Expiring" in result["message"]
    mock._tokens.clear()            # force another refresh: it must use the rotated token
    assert len(client.execute_query("SELECT fullName FROM allWorkers LIMIT 1")) == 1


@pytest.mark.parametrize("fault", ["429", "503"])
def test_throttling_and_gateway_errors_are_retried(client, mock, fault):
    client.execute_query("SELECT fullName FROM allWorkers LIMIT 1")
    mock.FAULTS.extend([fault, fault])
    assert len(client.execute_query("SELECT fullName FROM allWorkers LIMIT 4")) == 4


# ── catalog ────────────────────────────────────────────────────────────────

def test_catalog_has_wql_data_sources_and_reports_with_typed_columns(client):
    tables = {t.name: t for t in client.get_schemas()}
    assert {"allWorkers", "allSupervisoryOrganizations", "report/Headcount_by_Org",
            "report/Compensation_Summary"} <= set(tables)
    workers = {c.name: c for c in tables["allWorkers"].columns}
    assert workers["hireDate"].dtype == "Date"
    assert workers["supervisoryOrganization"].dtype == "Single instance"
    assert workers["fullName"].description == "Full Name"
    assert tables["allWorkers"].metadata_json["workday"]["kind"] == "wql"

    report = tables["report/Headcount_by_Org"]
    cols = {c.name: c for c in report.columns}
    assert cols["Hire_Date"].dtype == "Date" and cols["FTE"].dtype == "Numeric"
    assert cols["Worker"].dtype == "Single instance" and cols["Skills_group"].dtype == "Group"
    assert cols["Hire_Date"].description == "Hire Date"
    assert report.metadata_json["workday"]["kind"] == "raas"
    comp = tables["report/Compensation_Summary"].metadata_json["workday"]
    assert comp["prompts"] == "Effective_as_of_Date=2026-01-01"


def test_catalog_is_limited_to_the_configured_data_sources(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW", data_sources="allLocations, Journal Lines")
    assert {t.name for t in c.get_schemas()} == {"allLocations", "journalLines"}


def test_catalog_reaches_data_sources_by_the_api_clients_scopes_only(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW", discover_all=True)
    assert "journalLines" in {t.name for t in c.get_schemas()}


def test_catalog_pages_the_data_source_listing(client, mock, monkeypatch):
    import app.data_sources.clients.workday_client as module

    monkeypatch.setattr(module, "CATALOG_PAGE_SIZE", 2)
    names = {t.name for t in client.get_schemas()}
    assert {"allWorkers", "allSupervisoryOrganizations", "allLocations", "journalLines"} <= names
    listings = [p for m, p in mock.REQUEST_LOG if p.split("?")[0].endswith("/dataSources")]
    assert len(listings) >= 2


def test_get_schema_resolves_one_table_by_name(client):
    assert len(client.get_schema("allLocations").columns) == 4
    assert client.get_schema("report/Headcount_by_Org").name == "report/Headcount_by_Org"


def test_catalog_tables_render_their_kind_and_title_for_the_agent(client):
    from app.ai.context.sections.tables_schema_section import TablesSchemaContext
    from app.schemas.data_source_schema import DataSourceSummarySchema

    tables = client.get_schemas()
    ctx = TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="1", name="Workday", type="workday"), tables=tables)])
    out = ctx.render_combined(top_k_per_ds=len(tables), index_limit=200)
    assert 'kind="wql"' in out and 'kind="raas"' in out and 'title="All Workers"' in out
    assert 'prompts="Effective_as_of_Date=2026-01-01"' in out


# ── WQL ────────────────────────────────────────────────────────────────────

def test_wql_rows_are_typed_and_instance_fields_split_into_name_and_id(client):
    df = client.execute_query(
        "SELECT fullName, hireDate, isActive, supervisoryOrganization, annualBaseSalary, skills "
        "FROM allWorkers WHERE isActive = true ORDER BY annualBaseSalary DESC LIMIT 10")
    assert len(df) == 10
    assert pd.api.types.is_datetime64_any_dtype(df["hireDate"])
    assert pd.api.types.is_float_dtype(df["annualBaseSalary"])
    assert df["annualBaseSalary"].is_monotonic_decreasing
    assert df["supervisoryOrganization"].map(type).eq(str).all()
    assert df["supervisoryOrganization_id"].str.fullmatch(r"[0-9a-f]{32}").all()
    assert df["skills"].str.contains("; ").all() and "skills_ids" in df.columns


def test_wql_pages_through_large_results(base_url, mock):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW", page_size=50)
    df = c.execute_query("SELECT journalNumber, debitAmount FROM journalLines")
    assert len(df) == 360 and df["journalNumber"].is_unique
    pages = [p for m, p in mock.REQUEST_LOG if p.split("?")[0].endswith("/data")]
    assert len(pages) == 8      # 360 rows / 50 per page


def test_wql_row_cap_truncates_and_says_so(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW", max_rows=100, page_size=40)
    df = c.execute_query("SELECT journalNumber FROM journalLines")
    assert len(df) == 100
    assert "360" in df.attrs["bow_notice"]


def test_wql_aggregates_come_back_as_rows(client, mock):
    df = client.execute_query(
        "SELECT supervisoryOrganization, count(*) AS headcount, avg(annualBaseSalary) AS avgSalary "
        "FROM allWorkers GROUP BY supervisoryOrganization ORDER BY headcount DESC")
    assert df["headcount"].sum() == len(mock.WORKERS)
    assert set(df["supervisoryOrganization"]) >= {"Engineering", "Global Support"}


def test_a_long_wql_query_is_sent_in_a_post_body(client, mock):
    padding = " OR ".join(f"employeeID = '{21000 + i}'" for i in range(120))
    query = f"SELECT fullName FROM allWorkers WHERE {padding}"
    assert len(query) > 2048
    df = client.execute_query(query)
    assert len(df) > 0
    assert any(m == "POST" and p.split("?")[0].endswith("/data") for m, p in mock.REQUEST_LOG)


def test_a_wql_error_names_the_problem_for_the_agent(client):
    with pytest.raises(RuntimeError) as exc:
        client.execute_query("SELECT fullName, salary FROM allWorkers")
    assert "salary" in str(exc.value)
    with pytest.raises(RuntimeError) as exc:
        client.execute_query("SELECT fullName FROM allHumans")
    assert "allHumans" in str(exc.value)


def test_a_signed_in_user_sees_only_what_their_security_allows(base_url, mock):
    from fastapi.testclient import TestClient

    http = TestClient(mock.app)
    redirect = http.get("/acme/authorize", params={"client_id": "bow-client", "redirect_uri": "http://cb/x",
                                                   "state": "s"}, follow_redirects=False)
    code = redirect.headers["location"].split("code=")[1].split("&")[0]
    token = http.post("/ccx/oauth2/acme/token", data={"grant_type": "authorization_code", "code": code},
                      auth=("bow-client", "bow-secret")).json()["access_token"]
    user = WorkdayClient(host=base_url, tenant="acme", access_token=token)
    system = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                           refresh_token="RT-ISU-BOW")
    query = "SELECT fullName, supervisoryOrganization FROM allWorkers"
    mine = user.execute_query(query)
    assert set(mine["supervisoryOrganization"]) == {"Global Support"}
    assert len(system.execute_query(query)) > len(mine)


# ── RaaS ───────────────────────────────────────────────────────────────────

def test_report_rows_are_typed_from_the_xsd(client, mock):
    df = client.execute_query('{"report": "report/Headcount_by_Org"}')
    assert len(df) == len(mock.WORKERS)
    assert pd.api.types.is_datetime64_any_dtype(df["Hire_Date"])
    assert pd.api.types.is_float_dtype(df["FTE"])
    assert df["Active"].isin([True, False]).all()
    assert df["Skills_group"].str.contains("; ").all()


def test_report_prompts_default_from_the_url_and_can_be_overridden(client):
    defaulted = client.execute_query({"report": "Compensation_Summary"})
    earlier = client.execute_query({"report": "report/Compensation_Summary",
                                    "prompts": {"Effective_as_of_Date": "2016-01-01"}})
    assert 0 < len(earlier) < len(defaulted)
    assert pd.api.types.is_float_dtype(defaulted["Annual_Base_Salary"])


def test_a_missing_required_prompt_is_named(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", client_id="bow-client", client_secret="bow-secret",
                      refresh_token="RT-ISU-BOW", raas_reports="lmcneil/Compensation_Summary")
    with pytest.raises(RuntimeError, match="Effective_as_of_Date"):
        c.execute_query({"report": "Compensation_Summary"})


def test_only_configured_reports_can_be_queried(client):
    with pytest.raises(RuntimeError, match="Configured reports"):
        client.execute_query({"report": "report/Payroll_Register"})


def test_a_report_not_shared_with_the_integration_user_is_a_clear_403(base_url):
    c = WorkdayClient(host=base_url, tenant="acme", username="ISU_BOW", password="isu-password",
                      raas_reports="lmcneil/Payroll_Register")
    with pytest.raises(RuntimeError, match="403"):
        c.execute_query({"report": "Payroll_Register"})


def test_report_limit_caps_rows_and_says_so(client, mock):
    df = client.execute_query({"report": "report/Headcount_by_Org", "limit": 5})
    assert len(df) == 5 and str(len(mock.WORKERS)) in df.attrs["bow_notice"]


# ── through the agent's code run ───────────────────────────────────────────

def test_wql_with_rendered_parameters_runs_through_the_code_sandbox(client, mode):
    from tests.unit.test_query_params import _run_capturing

    code = ("return ds_clients['c'].execute_query("
            "\"SELECT fullName FROM allWorkers WHERE hireDate >= :since LIMIT 50\", params={'since': '2020-01-01'})")
    queries, _timings, error = _run_capturing(client, code)
    assert error is None
    assert "'2020-01-01'" in str(queries[0])


def test_a_report_spec_runs_through_the_code_sandbox(client, mode):
    from tests.unit.test_query_params import _run_capturing

    _queries, _timings, error = _run_capturing(
        client, "return ds_clients['c'].execute_query({'report': 'report/Headcount_by_Org', 'limit': 3})")
    assert error is None


# ── wiring ────────────────────────────────────────────────────────────────

def test_every_config_and_credential_field_reaches_the_client():
    """construct_client passes config + credentials (minus `oauth_*` keys,
    which only the sign-in endpoints read) by name: each must be a parameter."""
    from app.schemas.data_source_registry import REGISTRY

    entry = REGISTRY["workday"]
    params = set(inspect.signature(WorkdayClient.__init__).parameters)
    schemas = [entry.config_schema] + [v.schema for v in entry.credentials_auth.by_auth.values()]
    for schema in schemas:
        for name in schema.model_fields:
            if not name.startswith("oauth_"):
                assert name in params, (schema.__name__, name)


def test_sign_in_params_are_derived_from_host_and_tenant():
    from unittest.mock import MagicMock
    from app.services.connection_oauth_service import get_oauth_params

    conn = MagicMock(id="c1", type="workday")
    conn.decrypt_credentials.return_value = {"client_id": "x", "client_secret": "y", "refresh_token": "z",
                                             "oauth_client_id": "signin", "oauth_client_secret": "s"}
    conn.config = {"host": "https://wd2-impl-services1.workday.com/ccx/api/v1/acme_impl1"}
    params = get_oauth_params(conn)
    assert params["authorize_url"] == "https://wd2-impl-services1.workday.com/acme_impl1/authorize"
    assert params["token_url"] == "https://wd2-impl-services1.workday.com/ccx/oauth2/acme_impl1/token"
    assert params["client_id"] == "signin" and params["token_endpoint_auth_method"] == "client_secret_basic"

    conn.config = {"host": "wd2-impl-services1.workday.com", "tenant": "acme_impl1",
                   "oauth_authorize_url": "https://impl.workday.com/acme_impl1/authorize"}
    assert get_oauth_params(conn)["authorize_url"] == "https://impl.workday.com/acme_impl1/authorize"

    conn.decrypt_credentials.return_value = {"client_id": "x", "client_secret": "y", "refresh_token": "z"}
    with pytest.raises(ValueError, match="sign-in API client"):
        get_oauth_params(conn)


def test_a_sign_in_client_makes_oauth_the_default_member_mode():
    from app.services.connection_service import default_user_auth_modes

    assert default_user_auth_modes("workday", {}, {"oauth_client_id": "signin"}) == ["oauth"]
    assert default_user_auth_modes("workday", {}, {"client_id": "integration-only"}) is None
