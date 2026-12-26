"""Org setting `allow_public_sharing`: may reports be shared with anyone who
has the link?

When an org turns it off:
- no new public share can be created (see assert_public_sharing_allowed);
- a report already stored as 'public' is treated as 'internal' by the access
  check (ReportService._check_visibility): signed-in members of the report's
  org still open it, anonymous visitors and other orgs are refused.

The stored visibility is never rewritten, so turning the setting back on
restores the same links.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.services.org_setting_flag import org_setting_enabled

SETTING_KEY = "allow_public_sharing"


async def public_sharing_allowed(db: AsyncSession, organization_id) -> bool:
    return await org_setting_enabled(db, organization_id, SETTING_KEY)


async def assert_public_sharing_allowed(db: AsyncSession, organization_id) -> None:
    if not await public_sharing_allowed(db, organization_id):
        raise AppError.forbidden(
            ErrorCode.SHARING_PUBLIC_DISABLED,
            "Public link sharing is turned off for this organization",
        )
