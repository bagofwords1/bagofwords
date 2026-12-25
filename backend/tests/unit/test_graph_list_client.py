"""Unit tests for the SharePoint Lists client (graph_list_client).

All Graph traffic is mocked at the `_get` / `_get_with_prefer` level — these
tests cover the connector's own logic: list scoping, column filtering and
dtype mapping, the display→internal name translation that makes OData filters
work on renamed/digit-leading columns, spec parsing, and result flattening.
Shapes mirror real Graph responses captured from a live tenant.
"""
import json
from unittest.mock import patch

import pytest

from app.data_sources.clients.graph_list_client import SharepointListsClient


SITE_ID = "contoso.sharepoint.com,aaaa,bbbb"

LISTS_RESPONSE = {
    "value": [
        {
            "id": "list-expense",
            "name": "2017_Expense_Data",
            "displayName": "2017_Expense_Data",
            "webUrl": "https://contoso/sites/x/Lists/2017_Expense_Data",
            "list": {"hidden": False, "template": "genericList"},
        },
        {
            "id": "list-hidden",
            "name": "wte",
            "displayName": "Web Template Extensions",
            "list": {"hidden": True, "template": "webTemplateExtensionsList"},
        },
        {
            "id": "list-doclib",
            "name": "Shared Documents",
            "displayName": "Documents",
            "list": {"hidden": False, "template": "documentLibrary"},
        },
        {
            "id": "list-leads",
            "name": "Mock_Salesforce_Leads",
            "displayName": "Mock_Salesforce_Leads",
            "list": {"hidden": False, "template": "genericList"},
        },
    ]
}

# Real-world column shapes: renamed columns keep internal names field_1/field_2;
# the display name "2017" starts with a digit.
EXPENSE_COLUMNS = {
    "value": [
        {"name": "Title", "displayName": "Title", "text": {}},
        {"name": "LinkTitle", "displayName": "", "readOnly": True},
        {"name": "_ColorTag", "displayName": "Color Tag", "readOnly": True, "text": {}},
        {"name": "ComplianceAssetId", "displayName": "Compliance Asset Id", "readOnly": True, "text": {}},
        {"name": "field_1", "displayName": "Category", "text": {}},
        {"name": "field_2", "displayName": "2017", "number": {}},
        {"name": "ID", "displayName": "ID", "readOnly": True},
        {"name": "ContentType", "displayName": "Content Type"},
        {"name": "Modified", "displayName": "Modified", "readOnly": True, "dateTime": {}},
        {"name": "Created", "displayName": "Created", "readOnly": True, "dateTime": {}},
        {"name": "Author", "displayName": "Created By", "readOnly": True, "personOrGroup": {}},
        {"name": "Editor", "displayName": "Modified By", "readOnly": True, "personOrGroup": {}},
        {"name": "Attachments", "displayName": "Attachments"},
        {"name": "ItemChildCount", "displayName": "Item Child Count", "readOnly": True, "lookup": {}},
    ]
}


def make_client(**kwargs):
    client = SharepointListsClient(
        site_url="https://contoso.sharepoint.com/sites/x",
        access_token="tok",
        **kwargs,
    )
    client._site_id = SITE_ID
    return client


def patch_graph(client, items_pages=None):
    """Patch Graph GETs: lists + columns via _get, items via _get_with_prefer."""

    def fake_get(path, **kw):
        if "/lists?" in path or path.endswith("/lists"):
            return LISTS_RESPONSE
        if path.endswith("/columns"):
            return EXPENSE_COLUMNS
        raise AssertionError(f"unexpected _get: {path}")

    pages = list(items_pages or [])

    def fake_get_prefer(url, params):
        return pages.pop(0)

    return (
        patch.object(client, "_get", side_effect=fake_get),
        patch.object(client, "_get_with_prefer", side_effect=fake_get_prefer),
    )


class TestDiscovery:


    def test_lists_scope_restricts_by_name(self):
        client = make_client(lists="Mock_Salesforce_Leads")
        with patch.object(client, "_get", return_value=LISTS_RESPONSE):
            names = [l["displayName"] for l in client._included_lists()]
        assert names == ["Mock_Salesforce_Leads"]


class TestColumns:

    def test_schema_carries_internal_name_mapping(self):
        client = make_client()
        p1, _ = patch_graph(client)
        with p1:
            table = client.get_schemas()[0]
        mapping = table.metadata_json["sharepoint_list"]["internal_names"]
        assert mapping["Category"] == "field_1"
        assert mapping["2017"] == "field_2"


class TestSpecParsing:


    def test_invalid_json_raises(self):
        with pytest.raises(ValueError, match="Invalid JSON"):
            SharepointListsClient._parse_spec('{"list": ')


class TestExecuteQuery:
    ITEMS_PAGE = {
        "value": [
            {
                "id": "4",
                "createdDateTime": "2026-08-13T18:36:34Z",
                "lastModifiedDateTime": "2026-08-13T18:36:34Z",
                "createdBy": {"user": {"displayName": "Yochay Ettun"}},
                "lastModifiedBy": {"user": {"displayName": "Yochay Ettun"}},
                "fields": {"Title": "21", "field_1": "Total Expenses", "field_2": 5729.5},
            },
            {
                "id": "2",
                "fields": {"Title": "19", "field_1": "Other Expense 1"},  # field_2 omitted (null)
            },
        ]
    }


    def test_filter_translated_in_request(self):
        client = make_client()
        captured = {}

        def fake_get_prefer(url, params):
            captured.update(params or {})
            return {"value": []}

        def fake_get(path, **kw):
            if "/lists" in path and not path.endswith("/columns"):
                return LISTS_RESPONSE
            return EXPENSE_COLUMNS

        with patch.object(client, "_get", side_effect=fake_get), \
             patch.object(client, "_get_with_prefer", side_effect=fake_get_prefer):
            client.execute_query(json.dumps({
                "list": "2017_Expense_Data",
                "filter": "Category ne 'Total Expenses' and 2017 gt 1",
                "select": ["Category", "2017"],
            }))
        assert captured["$filter"] == (
            "fields/field_1 ne 'Total Expenses' and fields/field_2 gt 1"
        )
        assert "field_1" in captured["$expand"] and "field_2" in captured["$expand"]

    def test_unknown_list_lists_available(self):
        client = make_client()
        with patch.object(client, "_get", return_value=LISTS_RESPONSE):
            with pytest.raises(ValueError, match="Available lists"):
                client.execute_query('{"list": "Nope"}')


    def test_table_name_kwarg_supported(self):
        client = make_client()
        p1, p2 = patch_graph(client, items_pages=[self.ITEMS_PAGE])
        with p1, p2:
            df = client.execute_query(table_name="2017_Expense_Data")
        assert len(df) == 2


class TestRegistryWiring:

    def test_registry_entry_shape(self):
        from app.schemas.data_source_registry import REGISTRY
        entry = REGISTRY["sharepoint_lists"]
        assert entry.data_shape == "tables"
        assert entry.catalog_ownership == "shared"
        assert entry.catalog_nouns == ("list", "lists")
        assert "oauth" in entry.credentials_auth.by_auth


    def test_client_identity(self):
        client = make_client()
        assert client.is_document_based is False
        from app.data_sources.clients.base import Capability
        assert client.capabilities == {Capability.QUERY}
