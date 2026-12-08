"""Tell people a dashboard was shared with them (phase 8): the share email
with the dashboard's own /d link -- by its name when it has one -- and, to
the organization's members among them, the in-app notice.

One path for the share window's Notify (POST /artifacts/{id}/notify) and the
agent's artifact_settings tool. The caller has checked the capability to
share (dashboard_for(..., CAP_SHARE)); this checks what the dashboard itself
allows: it is published, and its stored rows may be delivered.

An attachment is the caller's: the route attaches the release's PDF (its
renderer lives with the /d exports); the agent's tool sends the link only.
"""
import logging
from typing import Awaitable, Callable, Optional

from sqlalchemy import select

from app.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)


async def org_member_ids_by_email(db, organization_id: str, emails: list[str]) -> dict[str, str]:
    """{email (lower-case): user id} for the addresses that belong to a
    current member of the organization."""
    from app.models.membership import Membership
    from app.models.user import User

    wanted = sorted({e.strip().lower() for e in emails if e and e.strip()})
    if not wanted:
        return {}
    rows = (await db.execute(
        select(User.id, User.email).join(Membership, Membership.user_id == User.id).where(
            Membership.organization_id == str(organization_id), Membership.deleted_at.is_(None),
        )
    )).all()
    by_email = {str(email).lower(): str(uid) for uid, email in rows if email}
    return {e: by_email[e] for e in wanted if e in by_email}


async def notify_share(db, artifact, *, actor, organization, recipients: list[str], channels: list,
                       message: Optional[str] = None,
                       attachment_builder: Optional[Callable[[], Awaitable[list]]] = None,
                       request=None):
    """Send the share notification. Returns notification_service's
    NotifyResponse. Raises AppError when the dashboard is not published, its
    rows may not be delivered, or email is asked for and none is set up."""
    from app.dependencies import _locale_from_org
    from app.ee.audit.service import audit_service
    from app.schemas.notification_schema import NotificationChannel, NotificationType
    from app.services import dashboard_access
    from app.services.dashboard_data import release_has_company_policy
    from app.services.email_client_resolver import is_outbound_available
    from app.services.inbox_service import inbox_service
    from app.services.notification_service import notification_service
    from app.settings.config import settings as app_settings

    release = await dashboard_access.published_release(db, artifact)
    if release is None:
        raise AppError.conflict(ErrorCode.DASHBOARD_SHARE_REQUIRES_PUBLISH)
    if await release_has_company_policy(db, release):
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Stored report delivery unavailable")
    if NotificationChannel.EMAIL in channels and not await is_outbound_available(
            db, str(organization.id), purpose="system"):
        raise AppError.bad_request(ErrorCode.VALIDATION, "Email notifications are not available (SMTP not configured)")

    share_url = f"{app_settings.bow_config.base_url}/d/{artifact.slug or artifact.id}"
    members = list((await org_member_ids_by_email(db, str(organization.id), recipients)).values())
    if members:
        try:
            # Deduplicated per dashboard (group_key): a person sharing just
            # reached is not told twice.
            await inbox_service.notify_dashboard_share(db, artifact=artifact, user_ids=members, actor_user=actor)
        except Exception:
            logger.warning("dashboard share: in-app notice failed", exc_info=True)  # the email still goes

    response = await notification_service.dispatch(
        attachment_builder=attachment_builder,
        notification_type=NotificationType.SHARE_DASHBOARD, channels=channels,
        recipients=recipients, share_url=share_url, report_title=artifact.title,
        sender_name=actor.name or actor.email, message=message,
        report_id=str(artifact.id), locale=_locale_from_org(organization),
        db=db, organization_id=str(organization.id),
    )
    try:
        await audit_service.log(db=db, organization_id=str(organization.id), action="dashboard.notification_sent",
                                user_id=str(actor.id), resource_type="artifact", resource_id=str(artifact.id),
                                details={"channels": [getattr(c, "value", c) for c in channels],
                                         "recipient_count": len(recipients)}, request=request)
    except Exception:
        pass
    return response
