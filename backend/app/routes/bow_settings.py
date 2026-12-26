import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.settings.config import settings
from app.dependencies import get_current_locale, get_current_organization, _locale_from_org, get_async_db  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (agent_execution, build_content, column_stats, completion …)
from app.models.organization import Organization

router = APIRouter()


def _product_updates_available() -> bool:
    from app.services.product_updates_service import prompt_available
    return prompt_available()

@router.get("/settings", tags=["settings"])
async def get_frontend_settings(db: AsyncSession = Depends(get_async_db)):
    """Get frontend configuration settings"""
    from app.core.auth import any_user_exists

    is_testing = os.getenv("TESTING", "").lower() == "true"

    # A fresh instance has nothing to sign in to: registration bootstraps the
    # first account without an invite, so the auth pages render a setup screen
    # instead of a login form. This says the instance is unclaimed, which is
    # already discoverable by attempting to register.
    setup_required = not await any_user_exists(db)

    # True when *any* transport exists — the global bow-config client or an
    # organization's own SMTP server. This is a pre-auth page with no org in
    # scope, so it cannot ask per-organization; asking only about the global
    # client hid password reset from orgs that configure SMTP through the UI.
    from app.services.email_client_resolver import any_smtp_configured

    smtp_enabled = await any_smtp_configured(db)
    
    return JSONResponse({
        "google_oauth": {
            "enabled": settings.bow_config.google_oauth.enabled,
        },
        "auth": {
            "mode": getattr(settings.bow_config, 'auth').mode if hasattr(settings.bow_config, 'auth') else 'hybrid'
        },
        "ldap": {"enabled": settings.bow_config.ldap.enabled},
        # Whether Settings → System logs is offered at all (instance admins only).
        "system_logs": {"enabled": settings.bow_config.system_logs.enabled},
        # Whether agent sandboxes exist for this deployment at all (Settings → Sandbox).
        "oidc_providers": [
            {
                "name": p.name,
                "enabled": p.enabled,
                # Display-only. `brand` picks the logo on the sign-in button and
                # is deliberately an enum rather than the raw issuer, which can
                # carry a tenant id and has no business on a public endpoint.
                "label": p.display_label(),
                "brand": p.brand(),
                "icon": p.icon,
            } for p in getattr(settings.bow_config, "oidc_providers", []) or []
        ],
        "saml_providers": [
            {"name": p.name, "enabled": True, "label": p.label or p.name,
             "brand": "custom", "protocol": "saml"}
            for p in settings.bow_config.saml_providers if p.enabled
        ],
        "features": {
            "allow_uninvited_signups": settings.bow_config.features.allow_uninvited_signups,
            "allow_multiple_organizations": settings.bow_config.features.allow_multiple_organizations,
            "verify_emails": settings.bow_config.features.verify_emails,
        },
        "deployment": {
            "type": settings.bow_config.deployment.type if hasattr(settings.bow_config, 'deployment') else "development",
        },
        "base_url": settings.bow_config.base_url,
        "intercom": {
            "enabled": settings.bow_config.intercom.enabled and not is_testing,
        },
        "telemetry": {
            "enabled": settings.bow_config.telemetry.enabled and not is_testing,
        },
        "smtp_enabled": smtp_enabled,
        "setup_required": setup_required,
        # The first sign-up offers "Send me product updates" only while the
        # instance is unclaimed and allowed to report to BOW.
        "product_updates_prompt": setup_required and _product_updates_available(),
        "version": settings.PROJECT_VERSION,
        "environment": settings.ENVIRONMENT,
        "i18n": {
            "default_locale": settings.bow_config.i18n.default_locale,
            "enabled_locales": settings.bow_config.i18n.enabled_locales,
            "fallback_locale": settings.bow_config.i18n.fallback_locale,
        },
    })


@router.get("/config/i18n", tags=["settings"])
async def get_i18n_config(request: Request):
    """Public i18n config: available locales and effective locale for this request.

    When an org header is present and valid, returns the org-overridden locale;
    otherwise returns the system default. X-Locale header (if in enabled list)
    takes highest priority.
    """
    i18n = settings.bow_config.i18n
    current_locale = await get_current_locale(request)

    org_locale = None
    org_id = request.headers.get("X-Organization-Id")
    if org_id:
        try:
            from app.dependencies import get_async_session
            from sqlalchemy import select
            async for db in get_async_session():
                org = (await db.execute(select(Organization).filter(Organization.id == org_id))).scalar_one_or_none()
                if org is not None:
                    org_locale = _locale_from_org(org)
                break
        except Exception:
            org_locale = None

    override = request.headers.get("X-Locale")
    if override and override in i18n.enabled_locales:
        current_locale = override
    elif org_locale:
        current_locale = org_locale

    return JSONResponse({
        "default_locale": i18n.default_locale,
        "enabled_locales": i18n.enabled_locales,
        "fallback_locale": i18n.fallback_locale,
        "current_locale": current_locale,
        "org_locale": org_locale,
    })
