"""Unit tests for SapDatasphereClient (SAP Datasphere semantic-layer OData).

Mocks the HTTP boundary only (a URL-dispatching fake requests.Session) and
asserts the behavior that matters:

- Auth: client_credentials grant is performed and cached; a per-user
  access_token short-circuits the token fetch entirely.
- Discovery: the catalog `assets` collection -> one Table per model named
  "Space/Model"; $metadata is parsed into role=measure / role=dimension columns
  (both explicit SAP measure annotations AND the numeric-type fallback).
- Space filter restricts discovery.
- Query: execute_query builds the correct analytical OData URL from
  select/filter/orderby/top, from a raw query string, and with analytic-model
  parameters ((P='v')/Set); parses `value` into a DataFrame; follows
  @odata.nextLink paging; honors max_rows.
- Robustness: DAC-protected model returning an empty `value` yields an empty
  DataFrame (no crash); test_connection classifies success / zero-asset / auth
  failure.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app.data_sources.clients.sap_datasphere_client import SapDatasphereClient


HOST = "mytenant.us10.hcs.cloud.sap"
TOKEN_URL = "https://sub.authentication.us10.hana.ondemand.com/oauth/token"

# --- canned payloads -------------------------------------------------------

CATALOG_ASSETS = {
    "value": [
        {
            "name": "SalesAnalyticModel",
            "spaceName": "SALES",
            "label": "Sales Analytic Model",
            "supportsAnalyticalQueries": True,
            "assetAnalyticalMetadataUrl": "/api/v1/dwc/consumption/analytical/SALES/SalesAnalyticModel/$metadata",
            "assetAnalyticalDataUrl": "/api/v1/dwc/consumption/analytical/SALES/SalesAnalyticModel/SalesAnalyticModel",
        },
        {
            "name": "CustomersView",
            "spaceName": "MARKETING",
            "label": "Customers",
            "supportsAnalyticalQueries": False,
            "assetRelationalMetadataUrl": "/api/v1/dwc/consumption/relational/MARKETING/CustomersView/$metadata",
            "assetRelationalDataUrl": "/api/v1/dwc/consumption/relational/MARKETING/CustomersView/CustomersView",
        },
    ]
}

# EntityType with: two string dimensions, two annotated measures (Revenue,
# Quantity), and a numeric property that is explicitly a dimension (Year).
METADATA_XML = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0">
  <edmx:DataServices>
    <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="SALES">
      <EntityType Name="SalesAnalyticModelType">
        <Property Name="Country" Type="Edm.String"/>
        <Property Name="Product" Type="Edm.String"/>
        <Property Name="Year" Type="Edm.Int32">
          <Annotation Term="com.sap.vocabularies.Analytics.v1.Dimension" Bool="true"/>
        </Property>
        <Property Name="Revenue" Type="Edm.Decimal">
          <Annotation Term="com.sap.vocabularies.Analytics.v1.Measure"/>
        </Property>
        <Property Name="Quantity" Type="Edm.Int64">
          <Annotation Term="Analytics.Measure" Bool="true"/>
        </Property>
        <Property Name="Customer_ID" Type="Edm.Int32"/>
      </EntityType>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>"""

# Relational view: no analytics annotations at all → numeric fallback applies.
CUSTOMERS_METADATA_XML = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0">
  <edmx:DataServices>
    <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="MARKETING">
      <EntityType Name="CustomersViewType">
        <Property Name="CustomerName" Type="Edm.String"/>
        <Property Name="Region" Type="Edm.String"/>
        <Property Name="LifetimeValue" Type="Edm.Decimal"/>
      </EntityType>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>"""


def _resp(status=200, payload=None, content: bytes = b"", text: str = ""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    r.content = content
    r.text = text or (json.dumps(payload) if payload is not None else "")
    return r


class FakeSession:
    """Routes GET/POST by URL substring to canned responses and records calls."""

    def __init__(self, query_pages=None):
        self.verify = True
        self.get_calls = []
        self.post_calls = []
        # query_pages: list of `value`-payloads returned successively for the
        # analytical data endpoint (to exercise @odata.nextLink paging).
        self._query_pages = list(query_pages or [{"value": []}])

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        # OAuth token endpoint.
        return _resp(200, {"access_token": "tech-tok", "expires_in": 3600})

    def get(self, url, **kwargs):
        self.get_calls.append(url)
        if "/catalog/assets" in url:
            return _resp(200, CATALOG_ASSETS)
        if url.endswith("/$metadata") and "SalesAnalyticModel" in url:
            return _resp(200, content=METADATA_XML.encode())
        if url.endswith("/$metadata") and "CustomersView" in url:
            return _resp(200, content=CUSTOMERS_METADATA_XML.encode())
        # Analytical / relational data endpoint (may be called with a query string).
        if "/consumption/analytical/" in url or "/consumption/relational/" in url:
            page = self._query_pages.pop(0) if self._query_pages else {"value": []}
            return _resp(200, page)
        return _resp(404, {}, text="not found")


def _client(space=None, access_token=None, session=None, **kw):
    c = SapDatasphereClient(
        host=HOST,
        token_url=TOKEN_URL,
        client_id="cid",
        client_secret="csecret",
        access_token=access_token,
        space=space,
        **kw,
    )
    c._http = session or FakeSession()
    return c


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class TestDiscovery:


    def test_aggregation_role_attribute_and_bool_false(self):
        xml = b"""<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0">
          <edmx:DataServices><Schema xmlns="http://docs.oasis-open.org/odata/ns/edm"
            xmlns:sap="http://www.sap.com/Protocols/SAPData" Namespace="X">
            <EntityType Name="T">
              <Property Name="Amount" Type="Edm.Decimal" sap:aggregation-role="measure"/>
              <Property Name="Plant" Type="Edm.Int32" sap:aggregation-role="dimension"/>
              <Property Name="NotAMeasure" Type="Edm.Decimal">
                <Annotation Term="Analytics.Measure" Bool="false"/>
              </Property>
            </EntityType></Schema></edmx:DataServices></edmx:Edmx>"""
        session = FakeSession()
        session.get = lambda url, **kw: _resp(200, content=xml)
        c = _client(session=session)
        cols = c._parse_metadata_columns("/x/$metadata")
        roles = {col.name: col.metadata["role"] for col in cols}
        assert roles == {"Amount": "measure", "Plant": "dimension", "NotAMeasure": "dimension"}

    def test_unreadable_metadata_is_reported_not_fatal(self):
        # A 403 on one asset's $metadata (DAC-protected model the technical user
        # can list but not read) must not fail the whole refresh: the asset is
        # left out and reported through unindexed_table_prefixes().
        session = FakeSession()
        orig_get = session.get

        def get(url, **kw):
            if url.endswith("/$metadata") and "SalesAnalyticModel" in url:
                return _resp(403, text="forbidden")
            return orig_get(url, **kw)

        session.get = get
        c = _client(session=session)
        c.reset_discovery()
        tables = c.get_schemas()
        assert [t.name for t in tables] == ["MARKETING/CustomersView"]
        assert c.unindexed_table_prefixes() == ["SALES/SalesAnalyticModel"]
        assert not getattr(c, "_discovery_failures", None)

    def test_asset_name_fallback_refuses_ambiguity(self):
        payload = {"value": [
            {"name": "Model", "spaceName": "A", "supportsAnalyticalQueries": True},
            {"name": "Model", "spaceName": "B", "supportsAnalyticalQueries": True},
        ]}
        session = FakeSession()
        session.get = lambda url, **kw: (_resp(200, payload) if "/catalog/assets" in url
                                         else _resp(200, content=CUSTOMERS_METADATA_XML.encode()))
        c = _client(session=session)
        with pytest.raises(ValueError, match="Ambiguous"):
            c.get_schema("Model")
        assert c.get_schema("A/Model").name == "A/Model"


    def test_space_filter_restricts_discovery(self):
        c = _client(space="SALES")
        names = [t.name for t in c.get_schemas()]
        assert names == ["SALES/SalesAnalyticModel"]


# --------------------------------------------------------------------------
# Query
# --------------------------------------------------------------------------

class TestQuery:
    def test_execute_query_builds_odata_url_from_kwargs(self):
        session = FakeSession(query_pages=[{"value": [
            {"Country": "US", "Revenue": 100},
            {"Country": "DE", "Revenue": 60},
        ]}])
        c = _client(session=session)
        df = c.execute_query(
            table_name="SALES/SalesAnalyticModel",
            select="Country,Revenue",
            orderby="Revenue desc",
            top=100,
        )
        assert isinstance(df, pd.DataFrame)
        assert list(df["Country"]) == ["US", "DE"]
        data_call = [u for u in session.get_calls if "/analytical/" in u and "$select" in u][0]
        assert "$select=Country,Revenue" in data_call
        assert "$orderby=Revenue%20desc" in data_call
        assert "$top=100" in data_call


    def test_execute_query_honors_max_rows(self):
        session = FakeSession(query_pages=[{"value": [{"n": i} for i in range(50)]}])
        c = _client(session=session)
        df = c.execute_query(table_name="SALES/SalesAnalyticModel", select="n", max_rows=10)
        assert len(df) == 10

    def test_dac_protected_empty_result_yields_empty_dataframe(self):
        # DAC-protected model returns an empty value array to a technical user.
        session = FakeSession(query_pages=[{"value": []}])
        c = _client(session=session)
        df = c.execute_query(table_name="SALES/SalesAnalyticModel", select="Country,Revenue")
        assert isinstance(df, pd.DataFrame) and df.empty

    def test_execute_query_requires_known_table(self):
        c = _client()
        with pytest.raises(ValueError):
            c.execute_query(table_name="SALES/DoesNotExist", select="X")


# --------------------------------------------------------------------------
# test_connection & prompt
# --------------------------------------------------------------------------

class TestConnectionAndPrompt:


    def test_connection_auth_failure_classified(self):
        session = FakeSession()
        session.post = lambda url, **kw: _resp(401, text="bad client")
        c = _client(session=session)
        result = c.test_connection()
        assert result["success"] is False
        assert "Authentication failed" in result["message"]

    def test_prompt_schema_renders_models(self):
        c = _client()
        text = c.prompt_schema()
        assert "SalesAnalyticModel" in text

    def test_description_includes_query_guide(self):
        c = _client()
        assert "SAP Datasphere Query Guide" in c.description
