"""Org setting `allow_access_requests`: may a member ask a dashboard's editors
for view access from the no-access page?

On by default. When an org turns it off:
- the no-access page shows no "Request access" button (just names the owner),
- the backend refuses new requests (see assert_access_requests_allowed),
- requests already sent stay visible to editors, who can still answer them.

Mirrors public_sharing_policy.py.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.services.org_setting_flag import org_setting_enabled

SETTING_KEY = "allow_access_requests"


async def access_requests_allowed(db: AsyncSession, organization_id) -> bool:
    return await org_setting_enabled(db, organization_id, SETTING_KEY)


async def assert_access_requests_allowed(db: AsyncSession, organization_id) -> None:
    if not await access_requests_allowed(db, organization_id):
        raise AppError.forbidden(
            ErrorCode.ACCESS_REQUEST_DISABLED,
            "Access requests are turned off for this organization",
        )
