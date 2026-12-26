"""Read one on/off organization setting.

Shared by the policy modules that each guard a feature behind an org setting
(`allow_public_sharing`, `allow_access_requests`, `allow_user_api_keys`): a
setting that was never stored is on.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def org_setting_enabled(db: AsyncSession, organization_id, setting_key: str) -> bool:
    from app.models.organization_settings import OrganizationSettings

    settings = (await db.execute(
        select(OrganizationSettings).where(
            OrganizationSettings.organization_id == str(organization_id)
        )
    )).scalar_one_or_none()
    if settings is None:
        return True
    cfg = settings.get_config(setting_key)
    if cfg is None:
        return True
    if hasattr(cfg, "value"):
        value = cfg.value
    elif isinstance(cfg, dict):
        # Entry stored without its metadata (e.g. {"value": false}); see
        # OrganizationSettingsService._repair_partial_feature.
        value = cfg.get("value", True)
    else:
        value = cfg
    return bool(value)
