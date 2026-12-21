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
