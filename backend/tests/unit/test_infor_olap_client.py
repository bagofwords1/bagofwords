"""Unit tests for InforOlapClient — all XMLA transport is mocked."""

from unittest.mock import MagicMock, patch

import pytest

from app.data_sources.clients.infor_olap_client import InforOlapClient

# ---------------------------------------------------------------------------
# Fixtures: canned XMLA SOAP response bodies (Discover/Execute rowsets).
# ---------------------------------------------------------------------------

def _discover_envelope(rows_xml: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        "<soap:Body>"
        '<DiscoverResponse xmlns="urn:schemas-microsoft-com:xml-analysis"><return>'
        '<root xmlns="urn:schemas-microsoft-com:xml-analysis:rowset">'
        f"{rows_xml}"
        "</root></return></DiscoverResponse>"
        "</soap:Body></soap:Envelope>"
    ).encode()


def _execute_envelope(rows_xml: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        "<soap:Body>"
        '<ExecuteResponse xmlns="urn:schemas-microsoft-com:xml-analysis"><return>'
        '<root xmlns="urn:schemas-microsoft-com:xml-analysis:rowset">'
        f"{rows_xml}"
        "</root></return></ExecuteResponse>"
        "</soap:Body></soap:Envelope>"
    ).encode()


CATALOGS_TWO = _discover_envelope(
    "<row><CATALOG_NAME>Finance</CATALOG_NAME></row>"
    "<row><CATALOG_NAME>Sales</CATALOG_NAME></row>"
)

CATALOGS_EMPTY = _discover_envelope("")

CUBES_FINANCE = _discover_envelope(
    "<row><CUBE_NAME>GL</CUBE_NAME><CUBE_CAPTION>General Ledger</CUBE_CAPTION>"
    "<CUBE_TYPE>CUBE</CUBE_TYPE><DESCRIPTION>GL cube</DESCRIPTION></row>"
    # A dimension-only row that must be filtered out.
    "<row><CUBE_NAME>$Account</CUBE_NAME><CUBE_TYPE>DIMENSION</CUBE_TYPE></row>"
)

HIERARCHIES_GL = _discover_envelope(
    "<row><HIERARCHY_NAME>Account</HIERARCHY_NAME>"
    "<HIERARCHY_UNIQUE_NAME>[Account]</HIERARCHY_UNIQUE_NAME>"
    "<HIERARCHY_CAPTION>Account</HIERARCHY_CAPTION>"
    "<DIMENSION_UNIQUE_NAME>[Account]</DIMENSION_UNIQUE_NAME></row>"
    # Measures-dimension hierarchy (DIMENSION_TYPE 2) must be skipped.
    "<row><HIERARCHY_NAME>Measures</HIERARCHY_NAME>"
    "<HIERARCHY_UNIQUE_NAME>[Measures]</HIERARCHY_UNIQUE_NAME>"
    "<DIMENSION_TYPE>2</DIMENSION_TYPE></row>"
)

MEASURES_GL = _discover_envelope(
    "<row><MEASURE_NAME>Amount</MEASURE_NAME>"
    "<MEASURE_UNIQUE_NAME>[Measures].[Amount]</MEASURE_UNIQUE_NAME>"
    "<MEASURE_CAPTION>Amount</MEASURE_CAPTION><DATA_TYPE>5</DATA_TYPE></row>"
)

EXECUTE_OK = _execute_envelope(
    "<row><Account>Cash</Account><Amount>100</Amount></row>"
    "<row><Account>Receivables</Account><Amount>250</Amount></row>"
)

EXECUTE_EMPTY = _execute_envelope("")

SOAP_FAULT = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
    b"<soap:Body><soap:Fault>"
    b"<faultcode>soap:Client</faultcode>"
    b"<faultstring>Invalid credentials</faultstring>"
    b"</soap:Fault></soap:Body></soap:Envelope>"
)

INFOR_SOAP_FAULT = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
    b"<soap:Body><soap:Fault>"
    b"<faultcode>soap:Server</faultcode>"
    b"<faultstring>An exception was thrown to inform the client about error condition.</faultstring>"
    b'<detail><Error ErrorCode="1042" '
    b'Description="The username or password is incorrect."/></detail>'
    b"</soap:Fault></soap:Body></soap:Envelope>"
)


def _make_response(body: bytes, status: int = 200, headers: dict = None):
    resp = MagicMock()
    resp.status_code = status
    resp.content = body
    resp.text = body.decode("utf-8", errors="ignore")
    resp.headers = headers or {}
    return resp


def _install_post(client: InforOlapClient, responses):
    session = MagicMock()
    iterator = iter(responses)

    def _post(url, data=None, headers=None, timeout=None, verify=None):
        try:
            return next(iterator)
        except StopIteration:  # pragma: no cover
            raise AssertionError(f"Unexpected extra POST to {url}")

    session.post.side_effect = _post
    client._http = session
    return session


def _client(**kwargs):
    return InforOlapClient(
        host="http://epm.example.com/bi/olap",
        username="u",
        password="p",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Connect / auth
# ---------------------------------------------------------------------------

class TestConnect:

    def test_connect_missing_creds_raises(self):
        client = InforOlapClient(host="http://epm.example.com/bi/olap")
        with pytest.raises(RuntimeError, match="username and password"):
            client.connect()


    def test_soap_fault_becomes_runtime_error(self):
        client = _client()
        _install_post(client, [_make_response(SOAP_FAULT)])
        with pytest.raises(RuntimeError, match="Invalid credentials"):
            client._list_catalogs()

    def test_infor_soap_fault_includes_error_code_and_description(self):
        client = _client()
        _install_post(client, [_make_response(INFOR_SOAP_FAULT)])
        with pytest.raises(RuntimeError, match=r"1042.*username or password"):
            client._list_catalogs()

    def test_http_error_raises(self):
        client = _client()
        _install_post(client, [_make_response(b"boom", status=500)])
        with pytest.raises(RuntimeError, match="HTTP 500"):
            client._list_catalogs()


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

class TestDiscovery:


    def test_get_schema_not_found(self):
        client = _client(catalog="Finance")
        _install_post(client, [
            _make_response(CUBES_FINANCE),
            _make_response(HIERARCHIES_GL),
            _make_response(MEASURES_GL),
        ])
        with pytest.raises(RuntimeError, match="Table not found"):
            client.get_schema("nope")


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------

class TestExecuteQuery:


    def test_empty_result_returns_empty_frame(self):
        client = _client(catalog="Finance")
        _install_post(client, [_make_response(EXECUTE_EMPTY)])
        df = client.execute_query("SELECT {} ON COLUMNS FROM [GL]")
        assert df.empty


    def test_empty_query_rejected(self):
        client = _client()
        with pytest.raises(ValueError, match="MDX query is required"):
            client.execute_query("   ")


# ---------------------------------------------------------------------------
# test_connection smoke / prompt / registry wiring
# ---------------------------------------------------------------------------

class TestTopLevel:
    def test_test_connection_ok(self):
        client = _client()
        _install_post(client, [_make_response(CATALOGS_TWO)])
        result = client.test_connection()
        assert result["success"] is True
        assert result["catalogs"] == 2

    def test_test_connection_empty(self):
        client = _client()
        _install_post(client, [_make_response(CATALOGS_EMPTY)])
        result = client.test_connection()
        assert result["success"] is True
        assert result["catalogs"] == 0
        assert "no olap databases" in result["message"].lower()


    def test_description_includes_system_prompt(self):
        client = _client()
        text = client.description
        assert "Infor OLAP" in text
        assert "MDX" in text

    def test_resolve_client_class(self):
        from app.schemas.data_source_registry import resolve_client_class
        assert resolve_client_class("infor_olap") is InforOlapClient


# ---------------------------------------------------------------------------
# Manager discovery (documented DISCOVER_DATASOURCES bootstrap)
# ---------------------------------------------------------------------------

DATASOURCES_ONE = _discover_envelope(
    "<row><DataSourceName>Planning</DataSourceName>"
    "<URL>http://internal-worker-01:8210/BI/APP/SOAP/OLAPDB/Planning</URL></row>"
)

DATASOURCES_TWO = _discover_envelope(
    "<row><DataSourceName>Planning</DataSourceName>"
    "<URL>http://internal-worker-01:8210/BI/APP/SOAP/OLAPDB/Planning</URL></row>"
    "<row><DataSourceName>Finance</DataSourceName>"
    "<URL>http://internal-worker-02:8215/BI/APP/SOAP/OLAPDB/Finance</URL></row>"
)

DATASOURCES_GUID = _discover_envelope(
    "<row><DataSourceName>Finance</DataSourceName>"
    "<URL>http://internal-manager:8200/BI/app/soap/OLAPDB/"
    "11111111-2222-3333-4444-555555555555</URL></row>"
)


def _manager_client(**kwargs):
    return InforOlapClient(
        host="http://203.0.113.5:8200/BI/APP/SOAP/OLAPDB",
        username="u",
        password="p",
        manager_discovery=True,
        **kwargs,
    )


class TestManagerDiscovery:


    def test_multiple_databases_without_catalog_raises(self):
        client = _manager_client()
        _install_post(client, [_make_response(DATASOURCES_TWO)])
        with pytest.raises(RuntimeError, match="Planning.*Finance|set Catalog"):
            client.connect()

    def test_unknown_catalog_lists_available(self):
        client = _manager_client(catalog="Nope")
        _install_post(client, [_make_response(DATASOURCES_TWO)])
        with pytest.raises(RuntimeError, match="not found.*Planning"):
            client.connect()


    def test_bootstrap_runs_once(self):
        client = _manager_client()
        session = _install_post(client, [
            _make_response(DATASOURCES_ONE),
            _make_response(CATALOGS_TWO),
        ])
        client.connect()
        client.connect()  # second call must not re-discover
        client._list_catalogs()
        assert session.post.call_count == 2  # one bootstrap + one DBSCHEMA_CATALOGS


# ---------------------------------------------------------------------------
# ION API Gateway authentication
# ---------------------------------------------------------------------------

class TestIonGateway:
    def test_client_credentials_mint_gateway_bearer_token(self):
        token_response = MagicMock()
        token_response.status_code = 200
        token_response.json.return_value = {
            "access_token": "gateway-token",
            "expires_in": 3600,
        }
        client = InforOlapClient(
            host="https://gateway.example.com/acme/EPM/BI/APP/SOAP/OLAPDB",
            username="epm-reader",
            password="epm-password",
            gateway_token_url="https://identity.example.com/oauth2/token",
            gateway_client_id="client-id",
            gateway_client_secret="client-secret",
            gateway_scope="olap.read",
        )

        with patch(
            "app.data_sources.clients.infor_olap_client.pinned_request",
            return_value=token_response,
        ) as token_post:
            client.connect()

        assert client._http.auth is None
        assert client._http.headers["Authorization"] == "Bearer gateway-token"
        request = token_post.call_args
        assert request.args == ("POST", "https://identity.example.com/oauth2/token")
        assert request.kwargs["data"] == {
            "grant_type": "client_credentials",
            "client_id": "client-id",
            "client_secret": "client-secret",
            "scope": "olap.read",
        }

    def test_gateway_manager_worker_and_query_flow(self):
        token_response = MagicMock(status_code=200)
        token_response.json.return_value = {
            "access_token": "gateway-token",
            "expires_in": 3600,
        }
        gateway_base = "https://gateway.example.com/acme/EPM"
        client = InforOlapClient(
            host=f"{gateway_base}/BI/APP/SOAP/OLAPDB",
            username="epm-reader",
            password="epm-password",
            catalog="Finance",
            tenant="tenant-one",
            manager_discovery=True,
            worker_url_base=gateway_base,
            gateway_token_url="https://identity.example.com/oauth2/token",
            gateway_client_id="client-id",
            gateway_client_secret="client-secret",
        )
        session = _install_post(client, [
            _make_response(DATASOURCES_GUID),
            _make_response(CUBES_FINANCE),
            _make_response(HIERARCHIES_GL),
            _make_response(MEASURES_GL),
            _make_response(EXECUTE_OK),
        ])
        session.headers = {}

        with patch(
            "app.data_sources.clients.infor_olap_client.pinned_request",
            return_value=token_response,
        ):
            tables = client.get_schemas()
            frame = client.execute_query(
                "SELECT {[Measures].[Amount]} ON COLUMNS FROM [GL]",
                "Finance/GL",
            )

        worker_url = (
            f"{gateway_base}/BI/app/soap/OLAPDB/"
            "11111111-2222-3333-4444-555555555555"
        )
        assert [table.name for table in tables] == ["Finance/GL"]
        assert list(frame["Account"]) == ["Cash", "Receivables"]
        assert session.headers["Authorization"] == "Bearer gateway-token"
        assert [call.args[0] for call in session.post.call_args_list] == [
            f"{gateway_base}/BI/APP/SOAP/OLAPDB",
            worker_url,
            worker_url,
            worker_url,
            worker_url,
        ]

    def test_gateway_401_refreshes_token_once(self):
        first_token = MagicMock(status_code=200)
        first_token.json.return_value = {"access_token": "first", "expires_in": 3600}
        second_token = MagicMock(status_code=200)
        second_token.json.return_value = {"access_token": "second", "expires_in": 3600}
        client = InforOlapClient(
            host="https://gateway.example.com/acme/EPM/BI/APP/SOAP/OLAPDB",
            username="epm-reader",
            password="epm-password",
            gateway_token_url="https://identity.example.com/oauth2/token",
            gateway_client_id="client-id",
            gateway_client_secret="client-secret",
        )

        with patch(
            "app.data_sources.clients.infor_olap_client.pinned_request",
            side_effect=[first_token, second_token],
        ) as token_post:
            client.connect()
            session = _install_post(client, [
                _make_response(b"expired", status=401),
                _make_response(CATALOGS_TWO),
            ])
            catalogs = client._list_catalogs()

        assert catalogs == ["Finance", "Sales"]
        assert token_post.call_count == 2
        assert session.post.call_count == 2


# ---------------------------------------------------------------------------
# test_connection failure classification
# ---------------------------------------------------------------------------

class TestFailureClassification:
    def test_dns_failure_reports_no_connectivity(self):
        import requests as _requests
        client = _client()
        session = MagicMock()
        session.post.side_effect = _requests.exceptions.ConnectionError(
            "NameResolutionError: Temporary failure in name resolution"
        )
        client._http = session
        result = client.test_connection()
        assert result["success"] is False
        assert result["connectivity"] is False
        assert "DNS" in result["message"]

    def test_404_with_httpapi_signature_includes_path_hint(self):
        client = _client()
        _install_post(client, [
            _make_response(b"Not Found", status=404, headers={"Server": "Microsoft-HTTPAPI/2.0"}),
        ])
        result = client.test_connection()
        assert result["success"] is False
        assert result["connectivity"] is True
        assert "BI/APP/SOAP/OLAPDB" in result["message"]


    def test_missing_host_reports_configuration_error(self):
        client = InforOlapClient(host="", username="u", password="p")
        result = client.test_connection()
        assert result["success"] is False
        assert "Configuration error" in result["message"]

    def test_manager_success_reports_worker_url(self):
        client = _manager_client(catalog="Planning")
        _install_post(client, [
            _make_response(DATASOURCES_ONE),
            _make_response(CATALOGS_TWO),
            # With a catalog configured, test_connection() also lists its cubes
            # (a third POST). The rowset carries no catalog name, so the shared
            # cubes fixture serves Planning as well as Finance.
            _make_response(CUBES_FINANCE),
        ])
        result = client.test_connection()
        assert result["success"] is True
        assert result["cubes"] == 1
        assert result["worker_url"] == "http://203.0.113.5:8210/BI/APP/SOAP/OLAPDB/Planning"
        assert "Worker URL" in result["message"]


# ---------------------------------------------------------------------------
# Catalog resolution shortcut (no network round trips per query)
# ---------------------------------------------------------------------------
