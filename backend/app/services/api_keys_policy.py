"""Org setting `allow_user_api_keys`: may members use personal API keys?

On by default. When an org turns it off:
- members cannot create personal API keys (see assert_user_api_keys_allowed);
- personal keys that already exist stop authenticating (ApiKeyService
  refuses them), for the REST API and for MCP alike;
- members can still list and revoke their keys.

Keys are never deleted or rewritten, so turning the setting back on restores
them. Service-account keys are not personal keys and are not affected.
Signing in to MCP with OAuth does not use API keys and is governed by
`mcp_enabled`, not by this setting.

Mirrors public_sharing_policy.py.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.services.org_setting_flag import org_setting_enabled

SETTING_KEY = "allow_user_api_keys"


async def user_api_keys_allowed(db: AsyncSession, organization_id) -> bool:
    return await org_setting_enabled(db, organization_id, SETTING_KEY)


async def assert_user_api_keys_allowed(db: AsyncSession, organization_id) -> None:
    if not await user_api_keys_allowed(db, organization_id):
        raise AppError.forbidden(
            ErrorCode.API_KEY_DISABLED_BY_ORG,
            "Personal API keys are turned off for this organization",
        )


# Slack for the clock difference between the browser that computed "in 90
# days" and this server.
_EXPIRY_GRACE_SECONDS = 300


async def bounded_key_expiry(
    db: AsyncSession, organization_id, requested: Optional[datetime]
) -> Optional[datetime]:
    """The expiry a new personal key gets under the org setting
    ``api_key_max_lifetime_days`` (Admin > Security).

    No limit: whatever was asked, including never. With a limit: a key asked
    for without an expiry gets the longest one allowed (so one-click "Generate"
    keeps working), and one asked to outlive the limit is refused, not
    shortened, so nobody holds a key that dies earlier than they were told.
    Keys that already exist are not touched.
    """
    from app.services.access_lifetime import api_key_max_lifetime

    limit = await api_key_max_lifetime(db, organization_id)
    if limit is None:
        return requested
    latest = datetime.utcnow() + limit
    if requested is None:
        return latest
    if (requested - latest).total_seconds() > _EXPIRY_GRACE_SECONDS:
        raise AppError.bad_request(
            ErrorCode.API_KEY_LIFETIME_TOO_LONG,
            f"This organization allows API keys for up to {limit.days} days",
            days=limit.days,
        )
    return requested
