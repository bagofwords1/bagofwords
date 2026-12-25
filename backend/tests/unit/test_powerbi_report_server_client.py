"""Unit tests for PowerBIReportServerClient.

Covers:
- URL normalization for different server_url shapes
- NTLM username composition with optional domain
- RDL XML parsing (CommandText, fields, parameters)
- get_schemas with mocked REST responses
- execute_query routing (pbix -> NotImplementedError, KPI -> ValueError)
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.data_sources.clients.powerbi_report_server_client import (
    PowerBIReportServerClient,
    _clr_to_dtype,
    _dax_to_dtype,
    _summarize_upstream,
)


FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------- URL / auth plumbing ---------- #


class TestUrlNormalization:

    def test_reports_suffix(self):
        c = PowerBIReportServerClient("http://pbi/Reports", "u", "p")
        assert c._api_base() == "http://pbi/Reports/api/v2.0"
        assert c._report_server_root() == "http://pbi"

    def test_full_api_url(self):
        c = PowerBIReportServerClient("http://pbi/Reports/api/v2.0", "u", "p")
        assert c._api_base() == "http://pbi/Reports/api/v2.0"
        assert c._report_server_root() == "http://pbi"

    def test_trailing_slash_stripped(self):
        c = PowerBIReportServerClient("http://pbi/", "u", "p")
        assert c._api_base() == "http://pbi/Reports/api/v2.0"


class TestNtlmUser:
    def test_domain_prepended_when_missing(self):
        c = PowerBIReportServerClient("http://pbi", "alice", "p", domain="CORP")
        assert c._ntlm_user() == "CORP\\alice"


class TestTlsVerification:
    """verify_ssl decides whether to verify; the CA bundle is only the trust store."""

    @pytest.mark.parametrize(
        "verify_ssl,ca_bundle_path,expected",
        [
            (True, None, True),
            (True, "/etc/ssl/corp.pem", "/etc/ssl/corp.pem"),
            (False, None, False),
            (False, "/etc/ssl/corp.pem", False),
        ],
    )
    def test_session_verify(self, verify_ssl, ca_bundle_path, expected):
        c = PowerBIReportServerClient(
            "https://pbi", "u", "p", verify_ssl=verify_ssl, ca_bundle_path=ca_bundle_path
        )
        with patch.object(PowerBIReportServerClient, "_prime_ntlm"):
            c.connect()
        assert c._session.verify == expected


class TestConstructorValidation:
    def test_requires_server_url(self):
        with pytest.raises(ValueError, match="server_url"):
            PowerBIReportServerClient("", "u", "p")

    def test_requires_username(self):
        with pytest.raises(ValueError, match="username"):
            PowerBIReportServerClient("http://pbi", "", "p")

    def test_requires_password(self):
        with pytest.raises(ValueError, match="password"):
            PowerBIReportServerClient("http://pbi", "u", None)


# ---------- helpers ---------- #


class TestHelpers:


    def test_clr_to_dtype_misc(self):
        assert _clr_to_dtype("System.String") == "string"
        assert _clr_to_dtype("System.Boolean") == "bool"
        assert _clr_to_dtype("System.DateTime") == "datetime"
        assert _clr_to_dtype(None) == "unknown"
        assert _clr_to_dtype("") == "unknown"


    def test_dax_to_dtype(self):
        assert _dax_to_dtype("Int64") == "int"
        assert _dax_to_dtype("Float64") == "float"
        assert _dax_to_dtype("String") == "string"
        assert _dax_to_dtype("DateTime") == "datetime"
        assert _dax_to_dtype("Boolean") == "bool"
        assert _dax_to_dtype(None) == "unknown"


    def test_summarize_upstream_dedups(self):
        srcs = [
            {"kind": "SQL", "connection_string": "Server=dw01"},
            {"kind": "SQL", "connection_string": "Server=dw01"},
            {"kind": "File", "connection_string": "c:\\x.xlsx"},
        ]
        out = _summarize_upstream(srcs)
        assert out == "SQL (Server=dw01); File: c:\\x.xlsx"


# ---------- RDL parser ---------- #


class TestRdlParser:

    def test_parse_invalid_xml_raises(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        with pytest.raises(RuntimeError, match="Invalid RDL XML"):
            c.parse_rdl_content(b"not xml")


# ---------- get_schemas with mocked HTTP ---------- #


def _mock_response(json_body=None, content=None, status=200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = json_body
    r.content = content or (json.dumps(json_body).encode() if json_body is not None else b"")
    r.text = r.content.decode("utf-8", errors="replace") if isinstance(r.content, bytes) else ""
    return r


class TestGetSchemasMocked:
    def _fake_session(self, responses_by_path):
        """Build a fake session where session.get(url, ...) routes by path suffix.

        Most-specific (longest) suffix wins, so /PowerBIReports(r1)/DataSources
        takes precedence over /DataSources.
        """
        session = MagicMock()
        ordered = sorted(responses_by_path.items(), key=lambda kv: len(kv[0]), reverse=True)

        def _get(url, **kwargs):
            for path, resp in ordered:
                if url.endswith(path):
                    return resp
            return _mock_response(status=404, json_body={"error": "not found"})

        session.get.side_effect = _get
        return session

    def test_pbix_only(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p", extract_pbix_schemas=False)
        pbi_reports = [{
            "Id": "r1",
            "Name": "Sales Dashboard",
            "Path": "/Sales Dashboard",
            "Size": 123,
            "ModifiedBy": "alice",
            "ModifiedDate": "2024-01-01T00:00:00Z",
            "CreatedBy": "alice",
            "ParentFolderId": "f1",
        }]
        responses = {
            "/PowerBIReports": _mock_response({"value": pbi_reports}),
            "/Reports": _mock_response({"value": []}),
            "/Datasets": _mock_response({"value": []}),
            "/Kpis": _mock_response({"value": []}),
            "/DataSources": _mock_response({"value": []}),
            "/PowerBIReports(r1)/DataSources": _mock_response({"value": [
                {"Name": "src1", "ConnectionString": "Server=sqlsrv", "DataModelDataSource": {
                    "Type": "Import", "Kind": "SQL", "AuthType": "Windows", "ModelConnectionName": "x"
                }}
            ]}),
            "/PowerBIReports(r1)/DataModelParameters": _mock_response({"value": []}),
            "/PowerBIReports(r1)/DataModelRoles": _mock_response({"value": []}),
        }
        c._session = self._fake_session(responses)

        tables = c.get_schemas()
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "pbix:Sales Dashboard"
        meta = t.metadata_json["powerbi_report_server"]
        assert meta["report_type"] == "PowerBIReport"
        assert meta["queryable"] is False
        assert len(meta["data_sources"]) == 1
        assert meta["data_sources"][0]["type"] == "Import"
        assert meta["data_sources"][0]["kind"] == "SQL"
        assert meta["upstream_source"] == "SQL (Server=sqlsrv)"
        assert "discovery" in meta["query_note"].lower()
        assert "Server=sqlsrv" in meta["query_note"]
        assert "discovery only" in (t.description or "").lower()

    def test_rdl_report_with_datasets(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        rdl_bytes = (FIXTURES_DIR / "pbirs_sample_report.rdl").read_bytes()

        responses = {
            "/PowerBIReports": _mock_response({"value": []}),
            "/Reports": _mock_response({"value": [{
                "Id": "rdl1", "Name": "Sales Report", "Path": "/Sales Report"
            }]}),
            "/Datasets": _mock_response({"value": []}),
            "/Kpis": _mock_response({"value": []}),
            "/DataSources": _mock_response({"value": []}),
            "/CatalogItems(rdl1)/Content/$value": _mock_response(content=rdl_bytes),
        }
        c._session = self._fake_session(responses)

        tables = c.get_schemas()
        assert len(tables) == 2
        names = sorted(t.name for t in tables)
        assert names == ["rdl:Sales Report/OrderDetails", "rdl:Sales Report/SalesByRegion"]

        sbr = next(t for t in tables if "SalesByRegion" in t.name)
        assert {c.name for c in sbr.columns} == {"Region", "TotalSales", "OrderCount"}
        meta = sbr.metadata_json["powerbi_report_server"]
        assert meta["report_type"] == "Report"
        assert meta["queryable"] is True
        assert "SUM(Amount)" in meta["command_text"]
        assert len(meta["report_parameters"]) == 3

    def test_pbix_schema_uplift(self):
        """When pbix schema extraction returns data, emit one Table per internal model table
        with real columns + measures, plus the umbrella discovery row."""
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        pbi_reports = [{
            "Id": "r1",
            "Name": "Sales Dashboard",
            "Path": "/Sales Dashboard",
            "ModifiedDate": "2024-01-01T00:00:00Z",
        }]
        responses = {
            "/PowerBIReports": _mock_response({"value": pbi_reports}),
            "/Reports": _mock_response({"value": []}),
            "/Datasets": _mock_response({"value": []}),
            "/Kpis": _mock_response({"value": []}),
            "/DataSources": _mock_response({"value": []}),
            "/PowerBIReports(r1)/DataSources": _mock_response({"value": []}),
            "/PowerBIReports(r1)/DataModelParameters": _mock_response({"value": []}),
            "/PowerBIReports(r1)/DataModelRoles": _mock_response({"value": []}),
        }
        c._session = self._fake_session(responses)

        fake_schema = {
            "source": "pbixray",
            "report_id": "r1",
            "report_name": "Sales Dashboard",
            "tables": [
                {
                    "name": "Orders",
                    "columns": [
                        {"name": "OrderID", "dtype": "int"},
                        {"name": "CustomerID", "dtype": "int"},
                        {"name": "Amount", "dtype": "float"},
                    ],
                    "measures": [
                        {"name": "Total Sales", "expression": "SUM(Orders[Amount])",
                         "display_folder": "", "description": ""}
                    ],
                },
                {
                    "name": "Customers",
                    "columns": [
                        {"name": "CustomerID", "dtype": "int"},
                        {"name": "Name", "dtype": "string"},
                    ],
                    "measures": [],
                },
            ],
            "relationships": [
                {"from_table": "Orders", "from_column": "CustomerID",
                 "to_table": "Customers", "to_column": "CustomerID",
                 "is_active": True, "cardinality": "many_to_one"},
            ],
        }
        c.extract_pbix_schema = MagicMock(return_value=fake_schema)

        tables = c.get_schemas()
        names = sorted(t.name for t in tables)
        assert names == [
            "pbix:Sales Dashboard",
            "pbix:Sales Dashboard/Customers",
            "pbix:Sales Dashboard/Orders",
        ]

        umbrella = next(t for t in tables if t.name == "pbix:Sales Dashboard")
        umb_meta = umbrella.metadata_json["powerbi_report_server"]
        assert umb_meta["schema_source"] == "pbixray"
        assert set(umb_meta["model_tables"]) == {"Orders", "Customers"}
        assert len(umb_meta["model_relationships"]) == 1

        orders = next(t for t in tables if t.name.endswith("/Orders"))
        assert {col.name for col in orders.columns} == {"OrderID", "CustomerID", "Amount"}
        assert len(orders.fks) == 1
        assert orders.fks[0].references_name == "pbix:Sales Dashboard/Customers"
        assert orders.fks[0].column.name == "CustomerID"
        orders_meta = orders.metadata_json["powerbi_report_server"]
        assert orders_meta["report_type"] == "PowerBIReportTable"
        assert orders_meta["model_table"] == "Orders"
        assert orders_meta["measures"][0]["name"] == "Total Sales"
        # queryable flips True under the default enable_pbix_query=True
        assert orders_meta["queryable"] is True

        customers = next(t for t in tables if t.name.endswith("/Customers"))
        assert {col.name for col in customers.columns} == {"CustomerID", "Name"}
        assert customers.fks == []


    def test_kpi(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        responses = {
            "/PowerBIReports": _mock_response({"value": []}),
            "/Reports": _mock_response({"value": []}),
            "/Datasets": _mock_response({"value": []}),
            "/Kpis": _mock_response({"value": [{
                "Id": "k1", "Name": "Sales KPI", "Path": "/Sales KPI",
                "ValueFormat": "Currency",
                "Visualization": "CylindricalGauge",
                "Values": {"Value": 100, "Goal": 150, "Status": -1},
            }]}),
            "/DataSources": _mock_response({"value": []}),
        }
        c._session = self._fake_session(responses)

        tables = c.get_schemas()
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "kpi:Sales KPI"
        meta = t.metadata_json["powerbi_report_server"]
        assert meta["report_type"] == "Kpi"
        assert meta["queryable"] is False
        assert meta["current_value"] == 100
        assert meta["goal_value"] == 150


# ---------- execute_query routing ---------- #


class TestExecuteQueryRouting:
    def _client_with_schemas(self, tables, **kwargs):
        c = PowerBIReportServerClient("http://pbi", "u", "p", **kwargs)
        c.get_schemas = MagicMock(return_value=tables)
        return c

    def test_pbix_raises_not_implemented_when_disabled(self):
        from app.ai.prompt_formatters import Table as PFTable
        tables = [PFTable(
            name="pbix:Sales", description="", columns=[], pks=[], fks=[], is_active=True,
            metadata_json={"powerbi_report_server": {
                "report_type": "PowerBIReport",
                "report_id": "r1",
                "upstream_source": "SQL (Server=dw01;Database=Sales)",
                "data_sources": [{
                    "kind": "SQL", "connection_string": "Server=dw01;Database=Sales", "auth_type": "Windows"
                }],
            }},
        )]
        c = self._client_with_schemas(tables, enable_pbix_query=False)
        with pytest.raises(NotImplementedError) as ei:
            c.execute_query(table_name="pbix:Sales")
        msg = str(ei.value)
        assert "disabled" in msg.lower()
        assert "Server=dw01" in msg

    def test_pbix_requires_query_when_enabled(self):
        from app.ai.prompt_formatters import Table as PFTable
        tables = [PFTable(
            name="pbix:Sales/Orders", description="", columns=[], pks=[], fks=[], is_active=True,
            metadata_json={"powerbi_report_server": {
                "report_type": "PowerBIReportTable",
                "report_id": "r1",
                "report_name": "Sales",
                "modified_date": "2024-01-01T00:00:00Z",
                "model_table": "Orders",
            }},
        )]
        c = self._client_with_schemas(tables)
        with pytest.raises(ValueError) as ei:
            c.execute_query(table_name="pbix:Sales/Orders")
        assert "query" in str(ei.value).lower()


    def test_pbix_query_missing_report_id(self):
        from app.ai.prompt_formatters import Table as PFTable
        tables = [PFTable(
            name="pbix:Broken", description="", columns=[], pks=[], fks=[], is_active=True,
            metadata_json={"powerbi_report_server": {
                "report_type": "PowerBIReport",
                # report_id missing
                "modified_date": "2024-01-01",
            }},
        )]
        c = self._client_with_schemas(tables)
        with pytest.raises(ValueError, match="report_id"):
            c.execute_query(table_name="pbix:Broken", query="SELECT 1")

    def test_kpi_raises_value_error(self):
        from app.ai.prompt_formatters import Table as PFTable
        tables = [PFTable(
            name="kpi:Revenue", description="", columns=[], pks=[], fks=[], is_active=True,
            metadata_json={"powerbi_report_server": {"report_type": "Kpi", "kpi_id": "k1"}},
        )]
        c = self._client_with_schemas(tables)
        with pytest.raises(ValueError, match="KPI"):
            c.execute_query(table_name="kpi:Revenue")


_REPORT_GUID = "6f1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b"
_DATASET_GUID = "0A1B2C3D-4E5F-4A6B-8C7D-8E9F0A1B2C3D"


class TestExportIdsAndFormat:
    """Report and dataset ids are GUIDs before any URL is built, and the
    export format is one the client turns into a DataFrame (CSV)."""

    @staticmethod
    def _client():
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        session = MagicMock()
        session.get.return_value = _mock_response(content=b"a,b\n1,2\n")
        session.get.return_value.headers = {"Content-Type": "text/csv"}
        session.post.return_value = _mock_response({"value": "a,b\n1,2\n"})
        c._session = session
        return c, session

    @staticmethod
    def _sent(session):
        return [("GET", call.args[0]) for call in session.get.call_args_list] + \
            [("POST", call.args[0]) for call in session.post.call_args_list]

    def _refused(self, **kwargs):
        from app.ai.code_execution.sql_guard import ReadOnlyViolation

        c, session = self._client()
        error = None
        try:
            c.execute_query(**kwargs)
        except Exception as exc:  # noqa: BLE001 - the type is asserted below
            error = exc
        assert self._sent(session) == [], f"request sent: {self._sent(session)!r}"
        assert isinstance(error, ReadOnlyViolation), f"not refused: {error!r}"


    @pytest.mark.parametrize("dataset_id", ["d1", _DATASET_GUID + ")/Model.GetData?(", ""])
    def test_dataset_id_must_be_a_guid(self, dataset_id):
        if dataset_id == "":
            # An empty id is "no dataset": the routing error, not a request.
            c, session = self._client()
            with pytest.raises(ValueError, match="requires one of"):
                c.execute_query(dataset_id=dataset_id)
            assert self._sent(session) == []
            return
        self._refused(dataset_id=dataset_id)

    @pytest.mark.parametrize("fmt", [
        "PDF", "EXCELOPENXML", "XML", "JSON", "CSV/../../System", "CSV ", "C" + chr(0x17F) + "V", "", None,
    ])
    def test_export_format_outside_the_list_refused(self, fmt):
        self._refused(report_id=_REPORT_GUID, format=fmt)


    def test_shared_dataset_sent(self):
        c, session = self._client()
        df = c.execute_query(dataset_id=_DATASET_GUID)
        assert list(df.columns) == ["a", "b"]
        assert self._sent(session) == [
            ("POST", f"http://pbi/Reports/api/v2.0/Datasets({_DATASET_GUID})/Model.GetData")]

    @staticmethod
    def _export_client(v2_status):
        """A session whose v2 export answers `v2_status`; the legacy URL
        access answers CSV. Records each GET with its query parameters."""
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        sent = []

        def _get(url, params=None, **_kwargs):
            sent.append((url, dict(params) if params is not None else None))
            if "/Export/" in url:
                r = _mock_response(content=b"a,b\n1,2\n", status=v2_status)
            elif url.endswith(f"/Reports({_REPORT_GUID})"):
                r = _mock_response({"Path": "/Sales/Monthly"})
            else:
                r = _mock_response(content=b"a,b\n1,2\n")
            r.headers = {"Content-Type": "text/csv"}
            return r

        session = MagicMock()
        session.get.side_effect = _get
        c._session = session
        return c, sent


    def test_parameter_key_that_is_not_text_refused(self):
        from app.ai.code_execution.sql_guard import ReadOnlyViolation

        c, sent = self._export_client(400)
        with pytest.raises(ReadOnlyViolation):
            c.execute_query(report_id=_REPORT_GUID, parameters={b"rs:Format": "PDF"})
        assert sent == []


    def test_report_parameters_reach_the_legacy_export_before_the_fixed_keys(self):
        c, sent = self._export_client(400)
        df = c.execute_query(report_id=_REPORT_GUID, parameters={"Region": "West", "format": "x"})
        assert list(df.columns) == ["a", "b"]
        legacy_url, legacy_params = sent[-1]
        assert legacy_url == "http://pbi/ReportServer?/Sales/Monthly"
        assert list(legacy_params.items()) == [
            ("Region", "West"), ("format", "x"), ("rs:Format", "CSV"), ("rs:Command", "Render")]

    def test_report_id_from_metadata_checked_too(self):
        from app.ai.prompt_formatters import Table as PFTable

        c, session = self._client()
        c.get_schemas = MagicMock(return_value=[PFTable(
            name="rdl:Sales", description="", columns=[], pks=[], fks=[], is_active=True,
            metadata_json={"powerbi_report_server": {"report_type": "Report", "report_id": "r1"}},
        )])
        from app.ai.code_execution.sql_guard import ReadOnlyViolation
        with pytest.raises(ReadOnlyViolation):
            c.execute_query(table_name="rdl:Sales")
        assert self._sent(session) == []


class TestEnsurePbixParquets:
    """Direct tests for the Parquet materialization + caching path."""


    def test_size_cap_rejects_oversized_pbix(self, tmp_path, monkeypatch):
        import app.data_sources.clients.powerbi_report_server_client as mod

        monkeypatch.setattr(mod, "_PBIX_DATA_CACHE_DIR", tmp_path)
        monkeypatch.setattr(mod, "_PBIX_MAX_BYTES", 10)

        c = PowerBIReportServerClient("http://pbi", "u", "p")
        c.download_catalog_item_content = MagicMock(return_value=b"x" * 100)

        with pytest.raises(RuntimeError, match="refusing to materialize"):
            c.ensure_pbix_parquets("rBig", "mdate", report_name="Huge")

    def test_two_connections_never_share_a_cached_report(self, tmp_path, monkeypatch):
        """The same report id and date on another server, or on the same
        server for another organization, is that connection's own report."""
        import sys
        import types

        import pandas as pd

        import app.data_sources.clients.powerbi_report_server_client as mod
        from app.data_sources.clients._duckdb_lockdown import bind_organization

        class FakeModel:
            def __init__(self, path):
                self.content = Path(path).read_bytes().decode()
                self.schema = pd.DataFrame({"TableName": ["Orders"]})

            def get_table(self, name):
                return pd.DataFrame({"source": [self.content]})

        monkeypatch.setitem(sys.modules, "pbixray", types.SimpleNamespace(PBIXRay=FakeModel))
        monkeypatch.setattr(mod, "_PBIX_DATA_CACHE_DIR", tmp_path)
        org_1, org_2 = "66666666-aaaa-4aaa-8aaa-666666666666", "77777777-bbbb-4bbb-8bbb-777777777777"
        clients = {
            "first": bind_organization(PowerBIReportServerClient("http://pbi-one.example.test", "u", "p"), org_1),
            "other server": bind_organization(PowerBIReportServerClient("http://pbi-two.example.test", "u", "p"), org_1),
            "other organization": bind_organization(
                PowerBIReportServerClient("http://pbi-one.example.test", "u", "p"), org_2),
        }
        for name, client in clients.items():
            client.download_catalog_item_content = MagicMock(return_value=name.encode())
        for name, client in clients.items():
            paths = client.ensure_pbix_parquets("rSame", "2024-01-01T00:00:00Z", report_name="Same")
            assert pd.read_parquet(paths["Orders"])["source"].tolist() == [name]
            client.download_catalog_item_content.assert_called_once()
        # The first connection's own copy is still served from its cache.
        clients["first"].download_catalog_item_content.reset_mock()
        paths = clients["first"].ensure_pbix_parquets("rSame", "2024-01-01T00:00:00Z", report_name="Same")
        assert pd.read_parquet(paths["Orders"])["source"].tolist() == ["first"]
        clients["first"].download_catalog_item_content.assert_not_called()


class TestDiscoveryFraming:
    """Framing must accurately describe pbix queryability and warn about snapshot staleness."""

    def test_description_default_flags_cached_snapshot(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        desc = c.description.lower()
        assert "parquet" in desc or "snapshot" in desc
        assert "upstream" in desc

    def test_description_when_query_disabled_flags_metadata_only(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p", enable_pbix_query=False)
        desc = c.description.lower()
        assert "not queryable" in desc


# ---------- test_connection error paths ---------- #


class TestTestConnection:
    def test_unauthorized(self):
        c = PowerBIReportServerClient("http://pbi", "u", "badpass")
        c.connect = MagicMock()
        c.get_system_info = MagicMock(side_effect=RuntimeError("HTTP 401 Unauthorized"))
        res = c.test_connection()
        assert res["success"] is False
        assert "Authentication failed" in res["message"]


    def test_auth_ok_but_catalog_list_fails(self):
        c = PowerBIReportServerClient("http://pbi", "u", "p")
        c.connect = MagicMock()
        c.get_system_info = MagicMock(return_value={"ProductName": "PBIRS", "ProductVersion": "1.0"})
        c.list_powerbi_reports = MagicMock(side_effect=RuntimeError("boom"))
        res = c.test_connection()
        assert res["success"] is False
        assert "could not list catalog" in res["message"]
        assert res["connectivity"] is True
