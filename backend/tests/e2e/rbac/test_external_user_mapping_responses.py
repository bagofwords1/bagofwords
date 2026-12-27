"""What the chat-identity mapping API returns about a pending link.

A pending link carries a verification token that is sent to the external
identity so its owner can attach it to their account. The token is a bearer
secret: whoever presents it completes the link. No listing may hand it out.
"""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from tests.fixtures.http import auth_headers


def _pending_link(org_id):
    # Direct write: a link is minted when an unknown chat user messages a
    # connected workspace; there is no API that creates one.
    from app.models.external_platform import ExternalPlatform
    from app.models.external_user_mapping import ExternalUserMapping
    from app.settings.database import create_async_session_factory

    token = uuid.uuid4().hex

    async def _write():
        async with create_async_session_factory()() as db:
            platform = ExternalPlatform(organization_id=org_id, platform_type="whatsapp",
                                        platform_config={})
            db.add(platform)
            await db.flush()
            db.add(ExternalUserMapping(
                organization_id=org_id, platform_id=platform.id, platform_type="whatsapp",
                external_user_id=f"wa-{uuid.uuid4().hex[:8]}", is_verified=False,
                verification_token=token,
                verification_expires_at=datetime.utcnow() + timedelta(hours=1),
            ))
            await db.commit()
            return str(platform.id)

    return asyncio.run(_write()), token


@pytest.mark.parametrize("viewer", ["admin", "member"])
def test_listing_mappings_never_returns_the_verification_token(
    test_client, bootstrap_admin, invite_user_to_org, viewer,
):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    users = {"admin": admin,
             "member": invite_user_to_org(org_id=org_id, admin_token=admin["token"])}
    platform_id, token = _pending_link(org_id)

    r = test_client.get(f"/api/settings/integrations/{platform_id}/users",
                        headers=auth_headers(users[viewer]["token"], org_id))

    assert r.status_code == 200, r.text
    assert len(r.json()) == 1, "the pending link should still be listed"
    assert token not in r.text
