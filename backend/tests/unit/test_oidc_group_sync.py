"""
Unit tests for OIDC group sync service and Graph API helper.

Tests the core logic without database or HTTP calls.
"""
import pytest
import json
import httpx
from unittest.mock import patch


# ── Graph API helper tests ──


@pytest.mark.asyncio
async def test_resolve_group_names_filters_non_groups():
    """Graph memberOf may return directoryRoles — only groups are extracted."""
    graph_response = {
        "value": [
            {
                "@odata.type": "#microsoft.graph.group",
                "id": "aaa-bbb-ccc",
                "displayName": "AllFabric",
            },
            {
                "@odata.type": "#microsoft.graph.directoryRole",
                "id": "role-123",
                "displayName": "Global Administrator",
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=graph_response)

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    class _Patched(original):
        def __init__(self, *a, **kw):
            kw["transport"] = transport
            super().__init__(*a, **kw)

    with patch.object(httpx, "AsyncClient", _Patched):
        from app.ee.oidc.graph_client import resolve_group_names
        result = await resolve_group_names("fake_token")

    assert "aaa-bbb-ccc" in result
    assert "role-123" not in result


@pytest.mark.asyncio
async def test_resolve_group_names_by_ids_asks_for_roles_and_units_too():
    """A directory role in the groups claim resolves instead of staying unnamed."""
    role_id = "85f43b45-99ae-43a0-a780-a05c119e8b9c"
    requested_types = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            return httpx.Response(200, json={"access_token": "app_token"})
        requested_types.append(json.loads(request.content)["types"])
        return httpx.Response(200, json={
            "value": [{
                "@odata.type": "#microsoft.graph.directoryRole",
                "id": role_id,
                "displayName": "Fabric Administrator",
            }]
        })

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    class _Patched(original):
        def __init__(self, *a, **kw):
            kw["transport"] = transport
            super().__init__(*a, **kw)

    with patch.object(httpx, "AsyncClient", _Patched):
        from app.ee.oidc.graph_client import resolve_group_names_by_ids
        result = await resolve_group_names_by_ids(
            group_ids=[role_id], tenant_id="t", client_id="c", client_secret="s"
        )

    assert requested_types == [["group", "directoryRole", "administrativeUnit"]]
    assert result == {role_id: "Fabric Administrator"}


# ── Unresolved-name labelling ──


def test_unresolved_label_only_applies_to_guids():
    """A GUID gets the placeholder; a readable claim value is kept as-is."""
    from app.ee.oidc.group_sync_service import unresolved_group_label

    assert unresolved_group_label("85f43b45-99ae-43a0-a780-a05c119e8b9c") == (
        "Unresolved directory group (85f43b45…)"
    )
    assert unresolved_group_label("Engineering") == "Engineering"
    assert unresolved_group_label("CN=Sales,OU=Groups,DC=corp") == "CN=Sales,OU=Groups,DC=corp"


def test_resolved_name_rejects_id_shaped_names():
    """A name equal to the id is legacy backfill, not a resolution."""
    from app.ee.oidc.group_sync_service import _resolved_name

    gid = "85f43b45-99ae-43a0-a780-a05c119e8b9c"
    assert _resolved_name({gid: gid}, gid) is None
    assert _resolved_name({gid: None}, gid) is None
    assert _resolved_name({gid: "  "}, gid) is None
    assert _resolved_name({}, gid) is None
    assert _resolved_name({gid: "PowerBI-ServicePrincipals"}, gid) == "PowerBI-ServicePrincipals"


# ── ID token parsing tests ──
