"""Welcome email sent once, just after a user registers.

Simple by design: a short greeting, a summary of the agents (data sources) the
user can already access, and a single CTA into the app. SMTP-gated; never raises
into the registration flow (callers fire it best-effort).
"""

import logging
from typing import List, Optional

logger = logging.getLogger(__name__)


async def _accessible_agent_names(db, user_id: str, org_id: str) -> List[str]:
    """Names of data sources ("agents") the user can access in this org."""
    from sqlalchemy import select
    from app.models.data_source import DataSource
    from app.core.permission_resolver import get_accessible_data_source_ids

    is_admin, accessible_ids = await get_accessible_data_source_ids(db, user_id, org_id)
    rows = (await db.execute(
        select(DataSource).where(
            DataSource.organization_id == org_id,
            DataSource.deleted_at.is_(None),
        )
    )).scalars().all()

    if is_admin:
        visible = rows
    else:
        allowed = set(accessible_ids)
        visible = [d for d in rows if d.is_public or str(d.id) in allowed]
    return [d.name for d in visible if d.name]


async def _welcome_organization_id(db, user_id: str, organization_id: Optional[str]):
    """The one organization the welcome email speaks for.

    The organization the caller says the user just joined, when the user really
    is a live member of it. Otherwise the most recently created live
    membership; memberships attached in the same moment are ordered by
    organization id, so the choice never depends on row order.
    """
    from sqlalchemy import select
    from app.models.membership import Membership

    rows = (await db.execute(
        select(Membership.organization_id).where(
            Membership.user_id == user_id,
            Membership.deleted_at.is_(None),
        ).order_by(Membership.created_at.desc(), Membership.organization_id.asc())
    )).scalars().all()
    if organization_id and str(organization_id) in {str(r) for r in rows}:
        return str(organization_id)
    return rows[0] if rows else None


WELCOME_EMAIL_KEY = "welcome_email"


def read_welcome_settings(config: Optional[dict]) -> dict:
    """An organization's welcome-email settings from ``OrganizationSettings.config``.

    ``custom`` says whether the organization's own wording is in use. When it
    is off, BOW's default email is sent and the saved wording is only kept so
    an admin can switch back to it. Missing or malformed values mean "not
    customized" -- an organization that never touched the setting sends
    exactly what it always did.

    ``format`` picks which of the organization's bodies goes out: ``text``
    (``body``, plain text) or ``html`` (``html``, the admin's own design). Both
    are kept, so switching format back and forth loses nothing.
    """
    raw = (config or {}).get(WELCOME_EMAIL_KEY)
    raw = raw if isinstance(raw, dict) else {}

    def _text(value):
        return value if isinstance(value, str) and value.strip() else None

    subject, body, html = _text(raw.get("subject")), _text(raw.get("body")), _text(raw.get("html"))
    custom = raw.get("custom")
    return {
        "custom": bool(subject or body or html) if custom is None else bool(custom),
        "format": "html" if raw.get("format") == "html" else "text",
        "subject": subject,
        "body": body,
        "html": html,
    }


async def _organization_welcome_settings(db, org_id: str) -> dict:
    from sqlalchemy import select
    from app.models.organization_settings import OrganizationSettings

    config = (await db.execute(
        select(OrganizationSettings.config).where(OrganizationSettings.organization_id == str(org_id))
    )).scalar_one_or_none()
    return read_welcome_settings(config)


async def build_welcome_email(db, user, org_id: Optional[str], custom: Optional[dict] = None):
    """``(subject, text, html)`` of the welcome email ``user`` gets for ``org_id``.

    ``html`` is None for a plain-text email. ``custom`` is
    ``{"subject", "body", "format", "html"}`` wording to use instead of what
    the organization has saved (the settings page previews unsaved drafts).
    In the HTML format an empty ``html`` means BOW's starting design.
    """
    from app.settings.config import settings
    from app.models.organization import Organization
    from app.services.email_copy import DEFAULT_WELCOME_HTML, welcome_email, welcome_email_html

    agent_names = await _accessible_agent_names(db, str(user.id), org_id) if org_id else []
    org_name = None
    if org_id:
        org = await db.get(Organization, org_id)
        org_name = getattr(org, "name", None)
        if custom is None:
            saved = await _organization_welcome_settings(db, org_id)
            custom = saved if saved["custom"] else None
    custom = custom or {}

    base_url = (settings.bow_config.base_url or "http://localhost:3000").rstrip("/")
    email = getattr(user, "email", None) or ""
    common = dict(
        organization_name=org_name,
        fallback_name=email.split("@", 1)[0] or None,
        custom_subject=custom.get("subject"),
    )
    if custom.get("format") == "html":
        return welcome_email_html(
            getattr(user, "name", None), agent_names, base_url,
            html=custom.get("html") or DEFAULT_WELCOME_HTML, **common,
        )
    subject, body = welcome_email(
        getattr(user, "name", None), agent_names, base_url,
        custom_body=custom.get("body"), **common,
    )
    return subject, body, None


async def send_welcome_email(user_id: str, organization_id: Optional[str] = None) -> None:
    """Send the welcome email. Safe to call fire-and-forget; swallows errors.

    One email per sign-up, for one organization: ``organization_id`` when the
    caller knows which one the user just joined, else see
    ``_welcome_organization_id``.
    """
    try:
        from app.dependencies import async_session_maker
        from app.models.user import User
        from app.services.notification_service import notification_service
        from app.services.email_client_resolver import is_outbound_available

        async with async_session_maker() as db:
            user = await db.get(User, user_id)
            if not user or not getattr(user, "email", None):
                return

            org_id = await _welcome_organization_id(db, user_id, organization_id)

            recipient = user.email
            subject, body, html = await build_welcome_email(db, user, org_id)

            # The org context is what lets this reach the organization's own SMTP
            # server; without it the welcome mail always leaves via the global
            # bow-config relay, and orgs with no global SMTP get nothing.
            if org_id and not await is_outbound_available(db, str(org_id), purpose="system"):
                return

            result = await notification_service.send_custom_email(
                recipients=[recipient],
                subject=subject,
                body=body,
                subtype="plain",
                # An HTML design goes out as multipart/alternative: the
                # derived text part plus the HTML clients prefer.
                html_alternative=html,
                retries=2,
                timeout=15,
                db=db,
                organization_id=str(org_id) if org_id else None,
                purpose="system",
            )
        if result.status != "sent":
            logger.error("Welcome email to %s failed: %s", recipient, result.error)
        else:
            logger.info("Welcome email to %s sent via %s", recipient, result.source)
    except Exception as e:
        logger.warning("Failed to send welcome email for user %s: %s", user_id, e)
