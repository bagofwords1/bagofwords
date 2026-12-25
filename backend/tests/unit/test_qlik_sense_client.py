"""Unit tests for QlikSenseClient — all REST + QIX I/O is mocked."""

import json
from unittest.mock import MagicMock

import pytest

from tests.utils.egress_fakes import one_shot
from app.data_sources.clients.qlik_sense_client import (
    QlikSenseClient,
    _build_hypercube_def,
    _hypercube_matrix_to_df,
)


def _basic_client(**kwargs):
    """Exercise the REST-only mode separately from rich Engine discovery."""
    return QlikSenseClient(include_master_items=False, include_lineage=False,
                           include_sheet_objects=False, **kwargs)


# ---------------------------------------------------------------------------
# REST fixtures (shapes from qlik.dev REST API docs)
# ---------------------------------------------------------------------------

USERS_ME_OK = {
    "id": "user-1",
    "subject": "auth0|abc",
    "email": "svc@acme.com",
    "tenantId": "tenant-1",
}

ITEMS_APPS_PAGE_1 = {
    "data": [
        {
            "id": "item-1",
            "resourceId": "app-1",
            "name": "Pipeline 2025",
            "spaceId": "sp-sales",
            "spaceName": "Sales",
            "resourceType": "app",
            "updatedAt": "2026-03-01T12:00:00Z",
        },
        {
            "id": "item-2",
            "resourceId": "app-2",
            "name": "Forecast",
            "spaceId": "sp-fin",
            "spaceName": "Finance",
            "resourceType": "app",
            "updatedAt": "2026-03-02T12:00:00Z",
        },
    ],
    "links": {"next": {"href": "https://tenant.qlikcloud.com/api/v1/items?page=2"}},
}

ITEMS_APPS_PAGE_2 = {
    "data": [
        {
            "id": "item-3",
            "resourceId": "app-3",
            "name": "Ops",
            "spaceId": "sp-ops",
            "spaceName": "Operations",
            "resourceType": "app",
            "updatedAt": "2026-03-03T12:00:00Z",
        },
    ],
    "links": {},
}


APP_METADATA_POPULATED = {
    "tables": [
        {"name": "Sales", "no_of_rows": 12345, "is_loose": False},
        {"name": "Customers", "no_of_rows": 420},
    ],
    "fields": [
        {"name": "OrderID", "src_tables": ["Sales", "Customers"], "tags": ["$key", "$integer"]},
        {"name": "Region", "src_tables": ["Sales"], "tags": ["$ascii", "$text"]},
        {"name": "Sales", "src_tables": ["Sales"], "tags": ["$numeric"]},
        {"name": "CustName", "src_tables": ["Customers"], "tags": ["$text"]},
    ],
}


# ---------------------------------------------------------------------------
# REST transport helpers
# ---------------------------------------------------------------------------

def _json_response(payload, status: int = 200):
    resp = MagicMock()
    resp.status_code = status
    resp.content = json.dumps(payload).encode("utf-8")
    resp.text = json.dumps(payload)
    resp.json = MagicMock(return_value=payload)
    return resp


def _install_rest(client: QlikSenseClient, url_to_payload, default=None):
    """
    Replace the client's HTTP session .get with a stub that routes by URL.
    `url_to_payload` is a dict of (path_or_full_url) -> payload (or callable).
    Missing URLs return `default` or raise AssertionError.
    """
    session = MagicMock()

    def _get(url, params=None, headers=None, timeout=None, verify=None):
        key = url
        match = url_to_payload.get(key)
        if match is None:
            # Try matching the suffix of url (everything after base_url)
            for candidate_key, payload in url_to_payload.items():
                if url.endswith(candidate_key):
                    match = payload
                    break
        if match is None:
            if default is not None:
                return _json_response(default)
            raise AssertionError(f"Unexpected GET {url} (params={params})")
        if callable(match):
            return _json_response(match(url, params))
        return _json_response(match)

    session.get.side_effect = _get
    client._http = session
    return session


# ---------------------------------------------------------------------------
# 1. Transport / auth
# ---------------------------------------------------------------------------

class TestTransport:
    def test_connect_requires_base_url(self):
        client = _basic_client(base_url="", api_key="x")
        with pytest.raises(RuntimeError, match="base_url is required"):
            client.connect()

    def test_connect_requires_some_credential(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key=None)
        with pytest.raises(RuntimeError, match="api_key or .*client_id"):
            client.connect()


# ---------------------------------------------------------------------------
# 2. test_connection
# ---------------------------------------------------------------------------

class TestTestConnection:

    def test_auth_failure(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        client.connect()
        err_resp = MagicMock(status_code=401, content=b"nope", text="nope")
        client._http = MagicMock()
        client._http.get.return_value = err_resp
        result = client.test_connection()
        assert result["success"] is False
        assert "Authentication failed" in result["message"]

    def test_empty_tenant(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        _install_rest(client, {
            "/api/v1/users/me": USERS_ME_OK,
            "/api/v1/items": {"data": [], "links": {}},
        })
        result = client.test_connection()
        assert result["success"] is True
        assert result["has_apps"] is False
        assert "no apps" in result["message"].lower()


# ---------------------------------------------------------------------------
# 3. list_apps — pagination + space filter
# ---------------------------------------------------------------------------

class TestListApps:

    def test_space_filter_by_id(self):
        client = QlikSenseClient(include_master_items=False, include_lineage=False, include_sheet_objects=False,
            base_url="https://tenant.qlikcloud.com",
            api_key="x",
            space_filter="sp-sales,sp-ops",
        )
        _install_rest(client, {
            "/api/v1/items": ITEMS_APPS_PAGE_1,
            "https://tenant.qlikcloud.com/api/v1/items?page=2": ITEMS_APPS_PAGE_2,
        })
        apps = client.list_apps()
        assert sorted(a["id"] for a in apps) == ["app-1", "app-3"]


# ---------------------------------------------------------------------------
# 4. get_schemas — REST fast path + QIX fallback + error isolation
# ---------------------------------------------------------------------------

class TestGetSchemas:


    def test_error_isolation_one_app_failure_does_not_abort(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x", max_concurrency=1)
        _install_rest(client, {
            "/api/v1/items": {"data": ITEMS_APPS_PAGE_1["data"], "links": {}},
            "/api/v1/apps/app-1/data/metadata": APP_METADATA_POPULATED,
            # app-2 metadata raises
        })
        # Make app-2 REST fetch raise
        original_rest = client._rest_get

        def _get_with_app2_blowup(path, params=None):
            if "app-2" in path:
                raise RuntimeError("simulated 403 on app-2")
            return original_rest(path, params=params)

        client._rest_get = _get_with_app2_blowup
        client._qix_get_tables_and_keys = lambda app_id: ([], [])
        tables = client.get_schemas()
        names = [t.name for t in tables]

        # app-1 fully materialized
        assert "Sales/Pipeline 2025/Sales" in names
        assert "Sales/Pipeline 2025/Customers" in names
        # app-2 stubbed out with an error entry, not dropped silently
        stubs = [t for t in tables if (t.metadata_json or {}).get("qlik_sense", {}).get("status") == "error"]
        assert len(stubs) == 1
        assert stubs[0].is_active is False
        # ...and reported, so the reindex keeps app-2's earlier tables.
        assert client.unindexed_table_prefixes() == [stubs[0].name]

        # The report describes the latest crawl only.
        _install_rest(client, {
            "/api/v1/items": {"data": ITEMS_APPS_PAGE_1["data"], "links": {}},
            "/api/v1/apps/app-1/data/metadata": APP_METADATA_POPULATED,
            "/api/v1/apps/app-2/data/metadata": APP_METADATA_POPULATED,
        })
        client._rest_get = original_rest
        client.get_schemas()
        assert client.unindexed_table_prefixes() == []

    def test_get_schema_by_full_name(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x", max_concurrency=1)
        _install_rest(client, {
            "/api/v1/items": {"data": ITEMS_APPS_PAGE_1["data"][:1], "links": {}},
            "/api/v1/apps/app-1/data/metadata": APP_METADATA_POPULATED,
        })
        tbl = client.get_schema("Sales/Pipeline 2025/Customers")
        assert [c.name for c in tbl.columns] == ["OrderID", "CustName"]

    def test_get_schema_not_found(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        _install_rest(client, {"/api/v1/items": {"data": [], "links": {}}})
        with pytest.raises(RuntimeError, match="Table not found"):
            client.get_schema("Missing/App/Table")


# ---------------------------------------------------------------------------
# 5. Hypercube helpers
# ---------------------------------------------------------------------------

class TestHypercubeBuilder:


    def test_matrix_to_df_handles_empty(self):
        defn = _build_hypercube_def(
            dimensions=["X"], measures=[], max_rows=10,
        )
        df = _hypercube_matrix_to_df(defn, [])
        assert list(df.columns) == ["X"]
        assert len(df) == 0


# ---------------------------------------------------------------------------
# 6. execute_query — QIX session driven by a fake WebSocket
# ---------------------------------------------------------------------------


class TestExecuteQuery:

    def test_requires_app(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        with pytest.raises(ValueError, match="app"):
            client.execute_query(dimensions=["X"])

    def test_requires_dim_or_measure(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        with pytest.raises(ValueError, match="dimension or measure"):
            client.execute_query(app="app-1")


# ---------------------------------------------------------------------------
# 7. Prompt / description
# ---------------------------------------------------------------------------

class TestDescription:
    def test_description_mentions_hypercube(self):
        client = _basic_client(base_url="https://tenant.qlikcloud.com", api_key="x")
        text = client.description
        assert "Qlik" in text
        assert "hypercube" in text.lower()
        # The three canonical examples are present
        assert "measures=" in text
        assert "filters=" in text
        assert "object_id=" in text
        assert "search=" in text


# ---------------------------------------------------------------------------
# 8. Helper: _tags_to_dtype
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. OAuth M2M (Client Credentials)
# ---------------------------------------------------------------------------

class TestOAuthM2M:
    def _oauth_client(self, **overrides):
        kwargs = dict(
            base_url="https://tenant.qlikcloud.com",
            client_id="cid-1",
            client_secret="sec-1",
        )
        kwargs.update(overrides)
        return _basic_client(**kwargs)


    def test_token_endpoint_failure_raises(self, monkeypatch):
        client = self._oauth_client()

        def _fake_post(url, data=None, headers=None, timeout=None, verify=None):
            return _json_response({"error": "invalid_client"}, status=401)

        monkeypatch.setattr(
            "app.data_sources.clients.qlik_sense_client.pinned_request", one_shot(_fake_post)
        )
        _install_rest(client, {"/api/v1/users/me": USERS_ME_OK})
        with pytest.raises(RuntimeError, match="OAuth token exchange failed"):
            client._rest_get("/api/v1/users/me")


    def test_custom_scope_is_forwarded(self, monkeypatch):
        client = self._oauth_client(scope="admin_classic")
        captured: dict = {}

        def _fake_post(url, data=None, headers=None, timeout=None, verify=None):
            captured.update(data or {})
            return _json_response({"access_token": "t", "expires_in": 3600})

        monkeypatch.setattr(
            "app.data_sources.clients.qlik_sense_client.pinned_request", one_shot(_fake_post)
        )
        _install_rest(client, {"/api/v1/users/me": USERS_ME_OK})
        client._rest_get("/api/v1/users/me")
        assert captured.get("scope") == "admin_classic"


# ---------------------------------------------------------------------------
# 9. QIX transport contract (regression)
# ---------------------------------------------------------------------------
