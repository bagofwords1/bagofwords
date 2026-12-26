"""Unit tests for QlikSenseOnPremClient — all QRS + QIX I/O is mocked.

The fixtures below are redacted copies of a real ``qlik_dump.json`` taken from a
Qlik Sense Enterprise 31.62.0.0 site: same key names, same nesting, same
oddities (an app whose model never loaded, master dimensions whose field
definitions come back empty, a key field linking five tables). Hostnames, GUIDs
and credentials are synthetic.
"""

import json
from typing import Any, Dict, List

import pytest

from app.data_sources.clients.qlik_sense_onprem_client import (
    QlikSenseOnPremClient,
)


# ---------------------------------------------------------------------------
# Certificate material — a throwaway self-signed pair so `load_cert_chain`
# (which only accepts file paths) has something real to load.
# ---------------------------------------------------------------------------


def _make_selfsigned():
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bow-test")])
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    encrypted_key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"hunter2"),
    ).decode()
    return cert_pem, key_pem, encrypted_key_pem


CERT_PEM, KEY_PEM, ENCRYPTED_KEY_PEM = _make_selfsigned()


def make_client(**overrides) -> QlikSenseOnPremClient:
    kwargs: Dict[str, Any] = {
        "server_url": "https://qlik.corp.example.com",
        "client_cert": CERT_PEM,
        "client_key": KEY_PEM,
        "verify_ssl": False,
    }
    kwargs.update(overrides)
    return QlikSenseOnPremClient(**kwargs)


# ---------------------------------------------------------------------------
# QRS fixtures
# ---------------------------------------------------------------------------

ABOUT = {"buildVersion": "31.62.0.0", "buildDate": "5/8/2026 10:00:00 AM", "requiresBootstrap": False}

STREAMS = [
    {"id": "str-everyone", "name": "Everyone", "createdDate": "2026-05-08T10:00:00.000Z"},
    {"id": "str-monitoring", "name": "Monitoring apps", "createdDate": "2026-05-08T10:00:00.000Z"},
    {"id": "str-finance", "name": "Finance", "createdDate": "2026-05-09T08:00:00.000Z"},
    {
        "id": "str-sales",
        "name": "Sales",
        "createdDate": "2026-05-09T08:00:00.000Z",
        "modifiedDate": "2026-05-09T08:00:00.000Z",
        "owner": {"userDirectory": "EXAMPLECORP", "userId": "dana", "name": "Dana Q"},
        "tags": [{"id": "tag-1", "name": "Governed"}],
        "customProperties": [
            {"id": "cp-1", "value": "Sales", "definition": {"id": "cpd-1", "name": "Department"}},
        ],
    },
]

APPS = [
    {
        "id": "app-consumer-sales",
        "name": "Consumer Sales",
        "description": "Retail sales analysis",
        "stream": {"id": "str-sales", "name": "Sales"},
        "published": True,
        "publishTime": "2026-05-10T09:00:00.000Z",
        "lastReloadTime": "2026-08-01T02:00:00.000Z",
        "createdDate": "2026-05-09T08:00:00.000Z",
        "modifiedDate": "2026-08-01T02:05:00.000Z",
        "modifiedByUserName": "EXAMPLECORP\\dana",
        "owner": {"userDirectory": "EXAMPLECORP", "userId": "dana", "name": "Dana Q"},
        "fileSize": 52428800,
        "availabilityStatus": 1,
        "tags": [{"id": "tag-1", "name": "Certified"}],
        "customProperties": [
            {"id": "cp-9", "value": "Production", "definition": {"id": "cpd-9", "name": "Environment"}},
        ],
    },
    {
        "id": "app-content-monitor",
        "name": "Content Monitor",
        "stream": {"id": "str-monitoring", "name": "Monitoring apps"},
        "published": True,
        "publishTime": "2026-05-08T10:30:00.000Z",
        # Never reloaded — this is the app that returns an empty data model.
        "lastReloadTime": None,
        "modifiedDate": "2026-05-08T10:30:00.000Z",
        "owner": {"userDirectory": "INTERNAL", "userId": "sa_repository", "name": "sa_repository"},
    },
    {
        "id": "app-financial-analysis",
        "name": "Financial Analysis",
        "stream": {"id": "str-finance", "name": "Finance"},
        "published": True,
        "publishTime": "2026-05-11T09:00:00.000Z",
        "lastReloadTime": "2026-07-30T02:00:00.000Z",
        "modifiedDate": "2026-07-30T02:10:00.000Z",
        "owner": {"userDirectory": "EXAMPLECORP", "userId": "morgan", "name": "Morgan R"},
    },
    {
        # Still in a personal work area — no stream at all.
        "id": "app-procurement-draft",
        "name": "Procurement(1)",
        "stream": None,
        "published": False,
        "publishTime": None,
        "lastReloadTime": "2026-07-29T02:00:00.000Z",
        "modifiedDate": "2026-07-29T02:00:00.000Z",
        "owner": {"userDirectory": "EXAMPLECORP", "userId": "alex", "name": "Alex P"},
    },
]

# /qrs/dataconnection/full hands back credentials in the clear.
DATA_CONNECTIONS = [
    {
        "id": "conn-1",
        "name": "monitor_apps_REST_operations_monitor",
        "type": "QvRestConnector.exe",
        "architecture": 0,
        "connectionstring": "CUSTOM CONNECT TO \"provider=QvRestConnector.exe;url=https://qlik.corp.example.com/qrs/app\"",
        "username": "EXAMPLECORP\\administrator",
        "password": "%%password%SuperSecret!123",
    },
    {
        "id": "conn-2",
        "name": "Sales QVDs",
        "type": "folder",
        "architecture": 0,
        "connectionstring": "D:\\QlikData\\QVD\\",
        "username": "",
        "password": "",
    },
]


# ---------------------------------------------------------------------------
# Engine fixtures
# ---------------------------------------------------------------------------

CONSUMER_SALES_QTR = [
    {
        "qName": "Sales",
        "qNoOfRows": 148000,
        "qLoose": False,
        "qComment": "Fact table, one row per order line",
        "qPos": {"qx": 120, "qy": 40},
        "qFields": [
            {
                "qName": "Order Number",
                "qTags": ["$key", "$numeric", "$integer"],
                "qnRows": 148000,
                "qnNonNulls": 148000,
                "qnTotalDistinctValues": 25000,
                "qnPresentDistinctValues": 25000,
                "qInformationDensity": 1,
                "qSubsetRatio": 1,
                "qKeyType": "PERFECT_KEY",
            },
            {
                "qName": "Sales Quantity",
                "qTags": ["$numeric", "$integer"],
                "qnRows": 148000,
                "qnNonNulls": 147800,
                "qnTotalDistinctValues": 96,
                "qInformationDensity": 0.9986,
                "qComment": "Units sold on the line",
            },
            {"qName": "Sales Price", "qTags": ["$numeric"], "qnRows": 148000},
            # A synthetic-key participant: no tags at all, density -1.
            {"qName": "%KeyRegionDate", "qTags": [], "qInformationDensity": -1,
             "qnNonNulls": 0, "qIsSynthetic": True},
        ],
    },
    {
        "qName": "Orders",
        "qNoOfRows": 25000,
        "qLoose": False,
        "qFields": [
            {"qName": "Order Number", "qTags": ["$key", "$numeric", "$integer"]},
            {"qName": "Order Date", "qTags": ["$date", "$numeric"]},
            {"qName": "Customer Number", "qTags": ["$key", "$numeric", "$integer"]},
        ],
    },
    {
        "qName": "Customers",
        "qNoOfRows": 3000,
        "qLoose": False,
        "qFields": [
            {"qName": "Customer Number", "qTags": ["$key", "$numeric", "$integer"]},
            {"qName": "Region Name", "qTags": ["$text", "$ascii"]},
            {"qName": "$Internal Load Ts", "qTags": ["$timestamp", "$hidden"]},
        ],
    },
]

CONSUMER_SALES_QK = [
    {"qKeyFields": ["Order Number"], "qTables": ["Sales", "Orders"]},
    {"qKeyFields": ["Customer Number"], "qTables": ["Orders", "Customers"]},
]

CONSUMER_SALES_MEASURES = [
    {
        "qInfo": {"qId": "meas-1", "qType": "measure"},
        "qMeta": {"title": "Northeast Revenue"},
        "qData": {
            "title": "Northeast Revenue",
            "description": "Revenue for the Northeast region only",
            "expression": 'Sum({$<[Region Name]={"Northeast"}>} [Sales Quantity]*[Sales Price])',
            "label": "NE Revenue",
        },
    },
    {
        "qInfo": {"qId": "meas-2", "qType": "measure"},
        "qMeta": {"title": "Total Quantity"},
        "qData": {
            "title": "Total Quantity",
            "description": "",
            "expression": "Sum([Sales Quantity])",
            "label": "",
        },
    },
]

# Master dimensions come back with `fields` as an empty string, not a list —
# qDimensionListDef's qData cannot resolve /qDim/qFieldDefs.
CONSUMER_SALES_DIMENSIONS = [
    {
        "qInfo": {"qId": "dim-1", "qType": "dimension"},
        "qMeta": {"title": "Region"},
        "qData": {"title": "Region", "description": "Sales region", "grouping": "N", "fields": ""},
    },
    {
        "qInfo": {"qId": "dim-2", "qType": "dimension"},
        "qMeta": {"title": "Product Hierarchy"},
        "qData": {"title": "Product Hierarchy", "description": "", "grouping": "H", "fields": ""},
    },
]

CONSUMER_SALES_VARIABLES = [
    {"qInfo": {"qId": "var-1"}, "qName": "vCurrency", "qData": {"definition": "'USD'"}},
    {
        "qInfo": {"qId": "var-2"},
        "qName": "vApiEndpoint",
        "qData": {"definition": "'https://api.example.com/v1?apikey=abc123def'"},
    },
]

CONSUMER_SALES_SHEETS = [
    {
        "qInfo": {"qId": "sheet-1", "qType": "sheet"},
        "qMeta": {"title": "Revenue Overview"},
        "qData": {"title": "Revenue Overview", "description": "Top-line revenue by region and month"},
    },
    {
        "qInfo": {"qId": "sheet-2", "qType": "sheet"},
        "qMeta": {"title": "Product Detail"},
        "qData": {"title": "Product Detail", "description": ""},
    },
]

CONSUMER_SALES_LINEAGE = [
    {"qDiscriminator": "lib://Sales QVDs/sales.qvd", "qStatement": ""},
    {"qDiscriminator": "lib://Sales QVDs/orders.qvd", "qStatement": ""},
    # Duplicated in the real dump — the same QVD is loaded twice.
    {"qDiscriminator": "lib://Sales QVDs/sales.qvd", "qStatement": ""},
    {
        "qDiscriminator": "Finance DB",
        "qStatement": "SELECT * FROM dbo.Ledger WHERE Year >= 2024;Password=SuperSecret!123",
    },
    {"qDiscriminator": "", "qStatement": "RESIDENT TempSales"},
]


class _CannedEngine:
    """Replays one app's Engine responses in the order the client asks for them."""

    def __init__(self, payload: Dict[str, Any]):
        self.payload = payload
        self.methods: List[str] = []

    async def rpc(self, handle, method, params):
        self.methods.append(method)
        if "raise_on" in self.payload and self.payload["raise_on"] == method:
            raise RuntimeError(self.payload.get("raise_msg") or "boom")
        if method == "OpenDoc":
            return {"qReturn": {"qHandle": 1}}
        if method == "GetAppLayout":
            return {"qLayout": {"qHasData": self.payload.get("has_data")}}
        if method == "GetTablesAndKeys":
            return {"qtr": self.payload.get("qtr") or [], "qk": self.payload.get("qk") or []}
        if method == "CreateSessionObject":
            qtype = (params[0].get("qInfo") or {}).get("qType")
            self._pending = qtype
            return {"qReturn": {"qHandle": 2}}
        if method == "GetLayout":
            key = {
                "MeasureList": ("qMeasureList", "measures"),
                "DimensionList": ("qDimensionList", "dimensions"),
                "VariableList": ("qVariableList", "variables"),
                "SheetList": ("qAppObjectList", "sheets"),
                "MasterObjectList": ("qAppObjectList", "master_objects"),
            }[self._pending]
            return {"qLayout": {key[0]: {"qItems": self.payload.get(key[1]) or []}}}
        if method == "GetObject":
            # Sheet trees are covered by test_qlik_onprem_sheet_objects.py;
            # these canned apps have no object definitions to return.
            return {"qReturn": {"qType": "GenericObject", "qHandle": None}}
        if method == "GetLineage":
            return self.payload.get("lineage") or []
        if method == "GetScript":
            return {"qScript": "x" * (self.payload.get("script_chars") or 0)}
        raise AssertionError(f"unexpected Engine method {method}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def install_engine(monkeypatch, client, payloads: Dict[str, Dict[str, Any]]):
    """Route each app id to its canned Engine responses."""
    engines: Dict[str, _CannedEngine] = {}

    def _session(app_id, user):
        engines[app_id] = _CannedEngine(payloads[app_id])
        engines[app_id].user = user
        return engines[app_id]

    monkeypatch.setattr(client, "_qix_session", _session)
    return engines


def install_qrs(client, routes: Dict[str, Any]):
    """Answer `_qrs_get` from a dict, recording the calls."""
    calls: List[Dict[str, Any]] = []

    def _get(path, params=None, user=None):
        calls.append({"path": path, "params": params, "user": user})
        if path not in routes:
            raise RuntimeError(f"unexpected QRS path {path}")
        return routes[path]

    client._qrs_get = _get  # type: ignore[method-assign]
    return calls


CONSUMER_SALES_PAYLOAD = {
    "has_data": True,
    "has_script": True,
    "file_name": "Consumer Sales",
    "state_names": ["Compare"],
    "section_access": True,
    "script_excerpt": "SECTION ACCESS;\nLOAD * INLINE [ACCESS, USERID];",
    "sheet_names": ["Revenue Overview", "Product Detail"],
    "lineage_sources": ["lib://Sales QVDs/sales.qvd", "lib://Sales QVDs/orders.qvd", "Finance DB"],
    "qtr": CONSUMER_SALES_QTR,
    "qk": CONSUMER_SALES_QK,
    "measures": CONSUMER_SALES_MEASURES,
    "dimensions": CONSUMER_SALES_DIMENSIONS,
    "variables": CONSUMER_SALES_VARIABLES,
    "sheets": CONSUMER_SALES_SHEETS,
    "lineage": CONSUMER_SALES_LINEAGE,
    "script_chars": 18000,
}


EMPTY_PAYLOAD = {
    "has_data": None, "qtr": [], "qk": [], "measures": [], "dimensions": [],
    "variables": [], "sheets": [], "lineage": [], "script_chars": 0,
}


# ---------------------------------------------------------------------------
# 1. Configuration and certificate material
# ---------------------------------------------------------------------------


class TestSetup:

    def test_missing_certificate_raises_an_actionable_error(self):
        client = QlikSenseOnPremClient(server_url="https://qlik.corp.example.com")
        with pytest.raises(RuntimeError, match="QMC"):
            client.connect()


    def test_encrypted_key_is_decrypted_once_at_materialization(self):
        """`requests` cannot carry a key passphrase, so it is spent up front."""
        client = make_client(client_key=ENCRYPTED_KEY_PEM, client_key_password="hunter2")
        client.connect()
        with open(client._key_path) as fh:
            written = fh.read()
        assert "ENCRYPTED" not in written
        assert "BEGIN PRIVATE KEY" in written
        client.close()

    def test_wrong_key_password_is_reported_plainly(self):
        client = make_client(client_key=ENCRYPTED_KEY_PEM, client_key_password="wrong")
        with pytest.raises(RuntimeError, match="decrypt the Qlik client key"):
            client.connect()

    def test_root_ca_becomes_the_verify_target(self):
        client = make_client(root_ca=CERT_PEM, verify_ssl=True)
        client.connect()
        assert client._verify_arg() == client._ca_path
        client.close()


# ---------------------------------------------------------------------------
# 2. The QRS request contract (xrfkey + X-Qlik-User)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.content = b"{}"
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class TestQrsRequestContract:
    def _capture(self, client, payload=None):
        seen: Dict[str, Any] = {}

        class _Session:
            def get(self_inner, url, **kwargs):
                seen["url"] = url
                seen.update(kwargs)
                return _FakeResponse(payload if payload is not None else {})

            def close(self_inner):
                pass

        client.connect()
        client._http = _Session()
        return seen

    def test_xrfkey_is_sent_in_both_the_query_string_and_the_header(self):
        """QRS rejects a request carrying only one of them, with an HTTP 400
        whose body never mentions xrfkey — so this is pinned."""
        client = make_client()
        seen = self._capture(client, ABOUT)
        client._qrs_get("about")

        assert seen["params"]["xrfkey"] == seen["headers"]["X-Qlik-Xrfkey"]
        assert len(seen["params"]["xrfkey"]) == 16
        client.close()


    def test_http_error_body_is_surfaced(self):
        client = make_client()
        client.connect()

        class _Session:
            def get(self, url, **kwargs):
                resp = _FakeResponse({}, status_code=403)
                resp.text = "Forbidden"
                return resp

            def close(self):
                pass

        client._http = _Session()
        with pytest.raises(RuntimeError, match="HTTP 403"):
            client._qrs_get("app/full")
        client.close()


# ---------------------------------------------------------------------------
# 3. Enumeration
# ---------------------------------------------------------------------------


class TestDataConnections:
    def test_credentials_never_leave_the_client(self):
        """/qrs/dataconnection/full returns every connection's password in the
        clear. Only the name and type are allowed past this method."""
        client = make_client()
        install_qrs(client, {"dataconnection/full": DATA_CONNECTIONS})
        conns = client.list_data_connections()

        blob = json.dumps(conns)
        assert "SuperSecret" not in blob
        assert "administrator" not in blob
        assert "connectionstring" not in blob
        assert {c["name"] for c in conns} == {"monitor_apps_REST_operations_monitor", "Sales QVDs"}


# ---------------------------------------------------------------------------
# 4. Data-model mapping
# ---------------------------------------------------------------------------


APP_ROW = {
    "id": "app-consumer-sales", "name": "Consumer Sales",
    "description": "Retail sales analysis",
    "space_id": "str-sales", "space_name": "Sales",
    "published": True, "publish_time": "2026-05-10T09:00:00.000Z",
    "last_reload": "2026-08-01T02:00:00.000Z",
    "created_at": "2026-05-09T08:00:00.000Z",
    "updated_at": "2026-08-01T02:05:00.000Z",
    "modified_by": "EXAMPLECORP\\dana",
    "owner": {"userDirectory": "EXAMPLECORP", "userId": "dana", "name": "Dana Q"},
    "file_size": 52428800,
    "availability_status": 1,
    "tags": ["Certified"],
    "custom_properties": {"Environment": ["Production"]},
}


class TestBuildDataTables:
    def _tables(self, **kwargs):
        client = make_client(**kwargs)
        # Routed even where the test does not read streams — otherwise the
        # stream lookup inside _app_meta would attempt a real HTTP request.
        install_qrs(client, {"stream/full": STREAMS})
        return {
            t.name: t
            for t in client._build_data_tables(
                APP_ROW, CONSUMER_SALES_QTR, CONSUMER_SALES_QK, CONSUMER_SALES_PAYLOAD
            )
        }


    def test_hub_keys_are_recorded_instead_of_fanned_out(self):
        """A key linking many tables would emit n*(n-1) edges that say nothing a
        single note doesn't."""
        client = make_client()
        install_qrs(client, {"stream/full": STREAMS})
        app = {"id": "a", "name": "Wide", "space_name": "S", "space_id": "s"}
        wide_tables = [f"T{i}" for i in range(20)]
        qtr = [{"qName": t, "qNoOfRows": 1, "qFields": [{"qName": "Date", "qTags": ["$key"]}]} for t in wide_tables]
        qk = [{"qKeyFields": ["Date"], "qTables": wide_tables}]

        built = client._build_data_tables(app, qtr, qk)

        assert all(t.fks == [] for t in built)
        meta = built[0].metadata_json["qlik_sense_onprem"]
        assert meta["associativeHubKeys"] == ["Date"]


# ---------------------------------------------------------------------------
# 5. Master items
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. Whole-app crawl
# ---------------------------------------------------------------------------


class TestCrawl:


    def test_unreadable_and_empty_apps_are_reported_as_unindexed(self, monkeypatch):
        """An app the Engine could not open (or that came back empty, as an
        app caught mid-reload does) is reported, so the reindex keeps its
        earlier tables instead of pruning them."""
        client = make_client()
        install_qrs(client, {"app/full": APPS[:3], "stream/full": STREAMS})
        install_engine(monkeypatch, client, {
            "app-consumer-sales": CONSUMER_SALES_PAYLOAD,
            "app-content-monitor": EMPTY_PAYLOAD,
            "app-financial-analysis": {**EMPTY_PAYLOAD, "raise_on": "OpenDoc",
                                       "raise_msg": "Engine busy"},
        })

        client.get_schemas()

        assert sorted(client.unindexed_table_prefixes()) == [
            "Finance/Financial Analysis", "Monitoring apps/Content Monitor",
        ]


    def test_get_schema_finds_a_table_by_its_full_name(self, monkeypatch):
        client = make_client()
        install_qrs(client, {"app/full": [APPS[0]], "stream/full": STREAMS})
        install_engine(monkeypatch, client, {"app-consumer-sales": CONSUMER_SALES_PAYLOAD})
        assert client.get_schema("Sales/Consumer Sales/Orders").name == "Sales/Consumer Sales/Orders"

    def test_get_schema_falls_back_to_the_bare_table_name(self, monkeypatch):
        client = make_client()
        install_qrs(client, {"app/full": [APPS[0]], "stream/full": STREAMS})
        install_engine(monkeypatch, client, {"app-consumer-sales": CONSUMER_SALES_PAYLOAD})
        assert client.get_schema("Orders").name == "Sales/Consumer Sales/Orders"


# ---------------------------------------------------------------------------
# 7. App resolution
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Query execution over the real transport
# ---------------------------------------------------------------------------


class TestExecuteQuery:


    def test_a_cube_with_neither_dimensions_nor_measures_is_rejected(self):
        client = make_client()
        with pytest.raises(ValueError, match="At least one dimension or measure"):
            client.execute_query(app="Sales/Consumer Sales")

    def test_app_is_required(self):
        client = make_client()
        with pytest.raises(ValueError, match="app"):
            client.execute_query(dimensions=["Region Name"])


# ---------------------------------------------------------------------------
# 9. Registry wiring
# ---------------------------------------------------------------------------


class TestMemberMappedIdentity:
    """Per-user auth for Qlik: the connection's certificate plus the member's
    Qlik account, taken from their admin-set attributes."""

    SYSTEM_CREDS = {"client_cert": CERT_PEM, "client_key": KEY_PEM}
    BINDINGS = {"user_id": "qlik_user_id"}


    @pytest.mark.parametrize("attributes", [None, {}, {"qlik_user_id": "  "}, {"other": "dana"}])
    def test_a_member_without_the_attribute_resolves_nothing(self, attributes):
        """No value → the field is reported missing (the resolver then blocks);
        it must never quietly become the default service identity."""
        from app.services.member_identity import resolve_bound_values

        values, missing = resolve_bound_values(self.BINDINGS, attributes)
        assert missing == ["user_id"]
        assert values == {}
