from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_async_db, get_current_organization
from app.models.user import User
from app.models.organization import Organization
from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.services.organization_settings_service import OrganizationSettingsService
from app.services import org_theme_service
from app.schemas.org_theme_schema import OrgThemeResponse, OrgThemeUpdate
from app.schemas.organization_settings_schema import (
    ConnectionAlertsUpdate,
    DashboardSchemaAlertsUpdate,
    EntraProfileSyncConfig,
    GoogleProfileSyncConfig,
    OrgSmtpSchema,
    OrgSmtpTestRequest,
    OrgSmtpTestResult,
    OrgSmtpUpdate,
    OrganizationSettingsSchema,
    OrganizationSettingsUpdate,
    SignupPolicySchema,
    DefaultMemberRoleSchema,
    NotifyRecipientPolicySchema,
    WelcomeEmailDraft,
    WelcomeEmailRendered,
    WelcomeEmailSettings,
    WelcomeEmailTestResult,
    WelcomeEmailUpdate,
)

router = APIRouter(tags=["organization_settings"])
settings_service = OrganizationSettingsService()

@router.get("/organization/settings", response_model=OrganizationSettingsSchema)
async def get_organization_settings(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The organization's settings. The response has the same fields for every
    caller; without manage_settings the admin-only ones hold their built-in
    defaults instead of the organization's values."""
    return await settings_service.get_settings_for_caller(db, organization, current_user)

@router.put("/organization/settings", response_model=OrganizationSettingsSchema)
@requires_permission('manage_settings')
async def update_organization_settings(
    settings: OrganizationSettingsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Update organization settings"""
    return await settings_service.update_settings(db, organization, current_user, settings)

@router.get("/organization/retention/preview")
@requires_permission('manage_settings')
async def preview_retention(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """What tonight's retention run would delete with the current settings:
    counts of reports, artifacts and files (nothing is deleted here)."""
    from sqlalchemy import select
    from app.models.organization_settings import OrganizationSettings
    from app.services.retention.jobs import preview

    config = (await db.execute(
        select(OrganizationSettings.config).where(OrganizationSettings.organization_id == str(organization.id))
    )).scalar_one_or_none()
    return await preview(db, str(organization.id), config or {})


@router.get("/organization/context_profile")
async def get_context_profile_overview(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The organization's context profile, the estimated fixed size of a call
    in each profile, and every built-in tool with its tier, size and override
    (app/ai/context_profiles.py). Read-only; changed through PUT
    /organization/settings (context_profile, context_tool_overrides)."""
    from app.services.context_profile_service import overview
    settings = await organization.get_settings(db)
    return overview(settings)


@router.post("/organization/settings/agents/{agent_name}")
@requires_permission('manage_settings')
async def update_agent_setting(
    agent_name: str,
    enabled: bool,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Enable/disable a specific agent"""
    return await settings_service.update_agent_setting(db, organization, current_user, agent_name, enabled) 


@router.post("/organization/general/icon", response_model=OrganizationSettingsSchema)
@requires_permission('manage_settings')
async def upload_general_icon(
    icon: UploadFile = File(...),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await settings_service.set_general_icon(db, organization, current_user, icon)


@router.delete("/organization/general/icon", response_model=OrganizationSettingsSchema)
@requires_permission('manage_settings')
async def delete_general_icon(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await settings_service.remove_general_icon(db, organization, current_user)


@router.get("/organization/locale")
async def get_organization_locale(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Effective locale for this org + enabled list + system default."""
    return await settings_service.get_locale(db, organization, current_user)


@router.put("/organization/locale")
@requires_permission('manage_settings')
async def update_organization_locale(
    payload: dict,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Set the org's locale override. Pass {"locale": "en|es|he"} or {"locale": null} to clear."""
    locale = payload.get("locale")
    return await settings_service.update_locale(db, organization, current_user, locale)


@router.get("/organization/theme", response_model=OrgThemeResponse)
async def get_organization_theme(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The organization's branding. Every member reads it: it is how their
    workspace is drawn."""
    return await org_theme_service.get_theme(db, organization, current_user)


@router.put("/organization/theme", response_model=OrgThemeResponse)
@requires_permission('manage_settings')
async def update_organization_theme(
    payload: OrgThemeUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Replace the organization's branding (colours, fonts, home page text)."""
    return await org_theme_service.update_theme(db, organization, current_user, payload)


@router.delete("/organization/theme", response_model=OrgThemeResponse)
@requires_permission('manage_settings')
async def reset_organization_theme(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Remove all branding, the background picture included."""
    return await org_theme_service.reset_theme(db, organization, current_user)


@router.post("/organization/theme/background", response_model=OrgThemeResponse)
@requires_permission('manage_settings')
async def upload_organization_theme_background(
    image: UploadFile = File(...),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await org_theme_service.set_background(db, organization, current_user, image)


@router.delete("/organization/theme/background", response_model=OrgThemeResponse)
@requires_permission('manage_settings')
async def delete_organization_theme_background(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await org_theme_service.remove_background(db, organization, current_user)


@router.get("/organization/connection-alerts")
@requires_permission('manage_settings')
async def get_organization_connection_alerts(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Whether the org sends connection down/restored alert emails (default on)."""
    return await settings_service.get_connection_alerts(db, organization, current_user)


@router.put("/organization/connection-alerts")
@requires_permission('manage_settings')
async def update_organization_connection_alerts(
    payload: ConnectionAlertsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Turn connection-alert emails on/off. Pass {"email_enabled": true|false}."""
    return await settings_service.update_connection_alerts(
        db, organization, current_user, payload.email_enabled)


@router.get("/organization/welcome-email", response_model=WelcomeEmailSettings)
@requires_permission('manage_settings')
async def get_organization_welcome_email(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The welcome email new members get: custom subject/body + the defaults."""
    return await settings_service.get_welcome_email(db, organization, current_user)


@router.put("/organization/welcome-email", response_model=WelcomeEmailSettings)
@requires_permission('manage_settings')
async def update_organization_welcome_email(
    payload: WelcomeEmailUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Save the wording. Null/empty subject or body keeps the default."""
    return await settings_service.update_welcome_email(db, organization, current_user, payload)


@router.post("/organization/welcome-email/preview", response_model=WelcomeEmailRendered)
@requires_permission('manage_settings')
async def preview_organization_welcome_email(
    payload: WelcomeEmailDraft,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Render (unsaved) wording as the caller would receive it."""
    return await settings_service.preview_welcome_email(db, organization, current_user, payload)


@router.post("/organization/welcome-email/test", response_model=WelcomeEmailTestResult)
@requires_permission('manage_settings')
async def test_organization_welcome_email(
    payload: WelcomeEmailDraft,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Send the rendered (unsaved) wording to the caller's own address."""
    return await settings_service.test_welcome_email(db, organization, current_user, payload)


@router.get("/organization/dashboard-schema-alerts")
@requires_permission('manage_settings')
async def get_organization_dashboard_schema_alerts(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Whether a schema change that affects published dashboards is also
    emailed (default off)."""
    return await settings_service.get_dashboard_schema_alerts(db, organization, current_user)


@router.put("/organization/dashboard-schema-alerts")
@requires_permission('manage_settings')
async def update_organization_dashboard_schema_alerts(
    payload: DashboardSchemaAlertsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Turn dashboard schema-alert emails on/off. Pass {"email_enabled": true|false}."""
    return await settings_service.update_dashboard_schema_alerts(
        db, organization, current_user, payload.email_enabled)


@router.get("/organization/timezone")
async def get_organization_timezone(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Org timezone override + effective tz (UTC fallback)."""
    return await settings_service.get_timezone(db, organization, current_user)


@router.put("/organization/timezone")
@requires_permission('manage_settings')
async def update_organization_timezone(
    payload: dict,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Set the org timezone. Pass {"timezone": "America/New_York"} or {"timezone": null} to clear."""
    timezone = payload.get("timezone")
    return await settings_service.update_timezone(db, organization, current_user, timezone)


@router.get("/organization/timezones")
async def list_supported_timezones(
    current_user: User = Depends(current_user),
):
    """Sorted IANA timezone names for the settings picker."""
    from zoneinfo import available_timezones
    return {"timezones": sorted(available_timezones())}


@router.get("/organization/week_start")
async def get_organization_week_start(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Org first-day-of-week override + the effective value (derived from locale)."""
    return await settings_service.get_week_start(db, organization, current_user)


@router.put("/organization/week_start")
@requires_permission('manage_settings')
async def update_organization_week_start(
    payload: dict,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Set the org first day of week. Pass {"week_start": "sunday"} or {"week_start": null} to auto-derive."""
    week_start = payload.get("week_start")
    return await settings_service.update_week_start(db, organization, current_user, week_start)


@router.get("/organization/signup-policy", response_model=SignupPolicySchema)
@requires_permission('full_admin_access')
async def get_signup_policy(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.get_signup_policy(db, organization, current_user)


@router.put("/organization/signup-policy", response_model=SignupPolicySchema)
@requires_permission('full_admin_access')
async def update_signup_policy(
    policy: SignupPolicySchema,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.update_signup_policy(db, organization, current_user, policy)


@router.get("/organization/notify-recipients", response_model=NotifyRecipientPolicySchema)
@requires_permission('manage_settings')
async def get_notify_recipient_policy(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Which outside email domains the agent may notify (off by default)."""
    return await settings_service.get_notify_recipient_policy(db, organization, current_user)


@router.put("/organization/notify-recipients", response_model=NotifyRecipientPolicySchema)
@requires_permission('manage_settings')
async def update_notify_recipient_policy(
    policy: NotifyRecipientPolicySchema,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Set the outside domains the agent may notify.
    Pass {"enabled": true, "allowed_domains": ["acme.com"]}."""
    return await settings_service.update_notify_recipient_policy(db, organization, current_user, policy)


@router.get("/organization/default-member-role", response_model=DefaultMemberRoleSchema)
@requires_permission('full_admin_access')
async def get_default_member_role(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.get_default_member_role(db, organization, current_user)


@router.put("/organization/default-member-role", response_model=DefaultMemberRoleSchema)
@requires_permission('full_admin_access')
async def update_default_member_role(
    payload: DefaultMemberRoleSchema,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.update_default_member_role(
        db, organization, current_user, payload.role
    )


# --- Entra ID profile / job-info sync (identity providers page) -----------

@router.get("/organization/identity/entra-profile-sync", response_model=EntraProfileSyncConfig)
@requires_permission('manage_identity_providers')
async def get_entra_profile_sync(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Return the org's Entra profile-sync setting (disabled by default)."""
    return await settings_service.get_entra_profile_sync(db, organization, current_user)


@router.put("/organization/identity/entra-profile-sync", response_model=EntraProfileSyncConfig)
@requires_permission('manage_identity_providers')
async def update_entra_profile_sync(
    payload: EntraProfileSyncConfig,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Enable/disable Entra profile sync and choose which Graph /me fields to store."""
    return await settings_service.update_entra_profile_sync(db, organization, current_user, payload)


@router.get("/organization/identity/entra-profile-sync/preview")
@requires_permission('manage_identity_providers')
async def preview_entra_profile_sync(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Sample values from the admin's own Graph /me, so they can see what each
    attribute contains before choosing which to sync into AI context."""
    return await settings_service.preview_entra_profile(db, organization, current_user)


# --- Google profile / job-info sync (identity providers page) --------------

@router.get("/organization/identity/google-profile-sync", response_model=GoogleProfileSyncConfig)
@requires_permission('manage_identity_providers')
async def get_google_profile_sync(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Return the org's Google profile-sync setting (disabled by default)."""
    return await settings_service.get_google_profile_sync(db, organization, current_user)


@router.put("/organization/identity/google-profile-sync", response_model=GoogleProfileSyncConfig)
@requires_permission('manage_identity_providers')
async def update_google_profile_sync(
    payload: GoogleProfileSyncConfig,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Enable/disable Google profile sync and choose which fields to store."""
    return await settings_service.update_google_profile_sync(db, organization, current_user, payload)


@router.get("/organization/identity/google-profile-sync/preview")
@requires_permission('manage_identity_providers')
async def preview_google_profile_sync(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Sample values from the admin's own Google profile, so they can see what
    each attribute contains before choosing which to sync into AI context."""
    return await settings_service.preview_google_profile(db, organization, current_user)


@router.get("/organization/smtp", response_model=OrgSmtpSchema)
@requires_permission('manage_settings')
async def get_org_smtp(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.get_smtp(db, organization, current_user)


@router.put("/organization/smtp", response_model=OrgSmtpSchema)
@requires_permission('manage_settings')
async def update_org_smtp(
    data: OrgSmtpUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await settings_service.update_smtp(db, organization, current_user, data)


@router.post("/organization/smtp/test", response_model=OrgSmtpTestResult)
@requires_permission('manage_settings')
async def test_org_smtp(
    data: OrgSmtpTestRequest = OrgSmtpTestRequest(),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Send a real test email through the org's configured transport.

    Sends rather than probing: a connect-and-auth check cannot see a relay that
    refuses the envelope sender or declines to relay, which is exactly what
    silently breaks in production.
    """
    return await settings_service.test_smtp(db, organization, current_user, data)


# --- PII protection (enterprise) ------------------------------------------

@router.get("/organization/pii/builtin-rules", response_model=dict)
@requires_permission('manage_settings')
async def get_pii_builtin_rules(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The built-in PII rule catalogue (code-defined) the settings page renders
    so admins can enable/disable each and override its replacement token."""
    from app.ee.license import has_feature
    from app.ai.llm.pii.builtin_rules import BUILTIN_PII_RULES
    from app.ai.llm.pii.detectors import detector_status
    return {
        "licensed": has_feature("pii_protection"),
        # Names / locations / organizations need a detector (Presidio); the
        # page offers those rules only when one is available on this instance.
        "detector": detector_status(),
        "rules": [
            {
                "id": r["id"],
                "name": r["name"],
                "replacement": r["replacement"],
                "pattern_count": len(r["patterns"]),
                # Rules added after policies existed are off until turned on.
                "enabled_by_default": r.get("enabled_by_default", True),
                "checksum": r.get("checksum"),
            }
            for r in BUILTIN_PII_RULES
        ],
    }


@router.post("/organization/pii/test", response_model=dict)
@requires_permission('manage_settings')
async def test_pii_redaction(
    payload: dict,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Dry-run the org's PII rules against sample text so admins can preview
    redaction from the settings page. Enterprise-gated. Previews the unsaved
    ``config`` it is given, for ``policy_id`` (Default when omitted).

    Returns the redacted text and a non-sensitive per-rule match summary.
    """
    from app.ee.license import has_feature
    if not has_feature("pii_protection"):
        raise HTTPException(status_code=402, detail="PII protection requires an enterprise license.")

    from app.ai.llm.pii.redactor import build_redactor, validate_pattern, PiiPromptBlockedError

    text = payload.get("text") or ""
    pii_config = payload.get("config")

    if not isinstance(pii_config, dict):
        return {"text": text, "matches": [], "blocked": False, "mode": "replace"}

    # Validate any inline custom patterns before compiling so the preview
    # surfaces regex errors just like a save would.
    for rule in pii_config.get("custom_rules") or []:
        for pat in (rule.get("patterns") or []):
            err = validate_pattern(pat)
            if err:
                raise HTTPException(status_code=400, detail=f"Rule '{rule.get('name', '')}': {err}")

    # Preview mode always treats the feature as enabled for the test, and runs
    # the policy being edited (Default when none is named).
    policy_id = payload.get("policy_id") if isinstance(payload.get("policy_id"), str) else None
    redactor = build_redactor({**pii_config, "enabled": True}, policy_id)
    if redactor is None:
        return {"text": text, "matches": [], "blocked": False, "mode": "replace"}

    try:
        # In a worker thread: a policy with detector rules runs a model (or an
        # HTTP call) to scan the text.
        import asyncio
        redacted, result = await asyncio.to_thread(redactor.apply, text)
        return {
            "text": redacted,
            "matches": result.matches,
            "blocked": False,
            "mode": redactor.mode,
        }
    except PiiPromptBlockedError as e:
        from app.ai.llm.pii.redactor import PiiDetectorUnavailableError
        return {
            "text": text, "matches": [{"name": n} for n in e.rule_names], "blocked": True, "mode": "block",
            "detector_unavailable": isinstance(e, PiiDetectorUnavailableError),
        }