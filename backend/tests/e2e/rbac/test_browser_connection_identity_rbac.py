"""Who may change a browser connection's identity.

Contract: how a connection presents itself to its sites (user agent, stealth,
...) is an admin's decision about a target. A member without connection
management can neither switch stealth on nor change the user agent.
"""
from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.e2e

_PATTERNS = ["https://portal.vendor.example/**"]


def test_a_member_cannot_change_a_connections_identity(
    create_connection, test_client, bootstrap_admin, invite_user_to_org,
):
    """Identity is an admin's decision about a target: someone without
    connection management must not be able to switch stealth on."""
    admin = bootstrap_admin("browseridentity")
    token, org_id = admin["token"], admin["org_id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    connection = create_connection(
        name=f"Portal {uuid.uuid4().hex[:6]}", type="browser", config={"url_patterns": _PATTERNS},
        credentials={}, user_token=token, org_id=org_id,
    )
    member = invite_user_to_org(org_id=org_id, admin_token=token)
    member_headers = {"Authorization": f"Bearer {member['token']}", "X-Organization-Id": str(org_id)}
    denied = test_client.put(
        f"/api/connections/{connection['id']}",
        json={"config": {"url_patterns": _PATTERNS, "stealth": True}}, headers=member_headers,
    )
    assert denied.status_code in (403, 404), denied.text
    stored = test_client.get(f"/api/connections/{connection['id']}", headers=headers).json()["config"]
    assert not stored.get("stealth")
