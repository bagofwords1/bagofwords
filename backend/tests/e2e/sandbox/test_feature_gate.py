"""E2E: the agent-sandbox gates that do not depend on a compute.

There is no deployment-wide switch. The Sandbox admin section and its routes
exist everywhere and need ``manage_sandboxes``; the role editor offers the two
sandbox permissions; and the feature stays off for an organization until its
admin turns it on through the sandbox routes.
"""
import pytest

from app.services.sandbox.feature import SANDBOX_ORG_PERMISSIONS, SANDBOX_RESOURCE_TYPES

pytestmark = pytest.mark.e2e

def _registry(test_client, headers):
    resp = test_client.get("/api/permissions/registry", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _offered_permissions(registry: dict) -> set:
    return {p for perms in registry["categories"].values() for p in perms}


def test_settings_payload_has_no_sandbox_switch(test_client):
    resp = test_client.get("/api/settings")
    assert resp.status_code == 200
    assert "agent_sandboxes" not in resp.json()


def test_role_editor_offers_sandbox_permissions(test_client, sandbox_cast):
    registry = _registry(test_client, sandbox_cast["admin"]["headers"])
    assert SANDBOX_ORG_PERMISSIONS <= _offered_permissions(registry)
    assert registry["resource_permissions"]["sandbox_environment"] == ["use"]
    # They join the existing rows rather than adding new ones.
    assert "use_agent_sandbox" in registry["categories"]["Code"]
    assert "manage_sandboxes" in registry["categories"]["Settings"]
    assert not (set(registry["resource_scoped_groups"]) & SANDBOX_RESOURCE_TYPES)
    # Adding them does not disturb what was there before.
    assert {"view_code", "run_custom_code", "manage_settings", "manage_llm"} <= _offered_permissions(registry)
    for merged, members in registry["merged_categories"].items():
        assert set(members) <= set(registry["categories"]), merged


def test_the_organization_switch_is_off_by_default(test_client, sandbox_cast):
    resp = test_client.get("/api/sandbox/status", headers=sandbox_cast["admin"]["headers"])
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"enabled": False}


@pytest.mark.parametrize("method, path", [
    ("get", "/api/sandbox/status"),
    ("get", "/api/sandbox/environments"),
    ("get", "/api/sandbox/compute-types"),
    ("get", "/api/sandbox/computes"),
    ("get", "/api/sandbox/sandboxes"),
    ("get", "/api/sandbox/settings"),
    ("put", "/api/sandbox/settings"),
])
def test_sandbox_admin_routes_need_manage_sandboxes(test_client, sandbox_cast, method, path):
    body = {"json": {"enabled": True}} if method == "put" else {}
    resp = getattr(test_client, method)(path, headers=sandbox_cast["member"]["headers"], **body)
    assert resp.status_code == 403, resp.text


def test_generic_settings_writer_cannot_touch_sandbox_settings(test_client, sandbox_cast):
    """The Sandbox settings tab is written only through the sandbox routes (manage_sandboxes)."""
    admin = sandbox_cast["admin"]["headers"]
    resp = test_client.put(
        "/api/organization/settings", json={"config": {"agent_sandboxes": {"enabled": True}}}, headers=admin,
    )
    assert resp.status_code == 403
    assert test_client.get("/api/sandbox/status", headers=admin).json()["enabled"] is False
