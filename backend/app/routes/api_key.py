from typing import List

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_async_db, get_current_organization
from app.core.auth import current_user, forbid_service_account_principal
from app.models.user import User
from app.models.organization import Organization
from app.schemas.api_key_schema import ApiKeyCreate, ApiKeyResponse, ApiKeyCreated, ApiKeyPolicy
from app.services.api_key_service import ApiKeyService
from app.services.api_keys_policy import user_api_keys_allowed, assert_user_api_keys_allowed, bounded_key_expiry
from app.services.access_lifetime import API_KEY_MAX_LIFETIME_DAYS, org_lifetime
from app.ee.audit.service import audit_service

async def _closed_key_organizations(db: AsyncSession, user: User) -> List[str]:
    """Organizations whose keys this user may not see or revoke: those where
    they are a member holding neither the workspace nor ``access_api`` (an app
    user whose role withholds it). Their keys there are refused anyway; the
    keys of every other organization stay theirs to manage, as before."""
    from app.core.permission_resolver import has_workspace_access, resolve_permissions
    from app.core.permissions_registry import API_ACCESS
    from app.models.membership import Membership

    org_ids = (await db.execute(
        select(Membership.organization_id).where(
            Membership.user_id == str(user.id), Membership.deleted_at.is_(None))
    )).scalars().all()
    closed = []
    for org_id in org_ids:
        permissions = (await resolve_permissions(db, str(user.id), str(org_id))).org_permissions
        # programmatic=False: the user's standing, not how this request signed in.
        if not (has_workspace_access(permissions, programmatic=False) or API_ACCESS in permissions):
            closed.append(str(org_id))
    return closed


# A leaked service-account key must not be able to mint more keys.
router = APIRouter(prefix="/api_keys", tags=["api_keys"], dependencies=[Depends(forbid_service_account_principal)])
api_key_service = ApiKeyService()


@router.post("", response_model=ApiKeyCreated)
async def create_api_key(
    data: ApiKeyCreate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Create a new API key for the current user within the current organization.

    The full key is only returned once upon creation. Store it securely.
    Refused (403 ``api_key.disabled_by_org``) when the organization has turned
    off personal API keys (org setting ``allow_user_api_keys``).
    """
    await assert_user_api_keys_allowed(db, organization.id)
    # Org setting api_key_max_lifetime_days: 400 ``api_key.lifetime_too_long``
    # when the key is asked to outlive it; no expiry asked = the longest allowed.
    data = data.model_copy(update={"expires_at": await bounded_key_expiry(db, organization.id, data.expires_at)})
    result = await api_key_service.create_api_key(db, data, user, organization)
    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="api_key.created",
            user_id=user.id,
            resource_type="api_key",
            resource_id=result.id,
            details={"name": data.name},
            request=request,
        )
    except Exception:
        pass
    return result


@router.get("/policy", response_model=ApiKeyPolicy)
async def get_api_key_policy(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """What the current organization lets a member do with personal API keys.

    Any member may read it: the profile and MCP panels use it to explain why
    keys cannot be created (and why existing ones no longer work) instead of
    showing a Generate button that would be refused.
    """
    mcp_cfg = organization.settings.get_config("mcp_enabled") if organization.settings else None
    mcp_enabled = bool(getattr(mcp_cfg, "value", True)) if mcp_cfg is not None else True
    return ApiKeyPolicy(
        personal_keys_allowed=await user_api_keys_allowed(db, organization.id),
        mcp_enabled=mcp_enabled,
        max_lifetime_days=(await org_lifetime(db, organization.id, API_KEY_MAX_LIFETIME_DAYS)) or None,
    )


@router.get("", response_model=List[ApiKeyResponse])
async def list_api_keys(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(current_user),
):
    """List the current user's API keys, except those of an organization where
    they are an app user without ``access_api``. No organization is required."""
    return await api_key_service.list_api_keys(
        db, user, exclude_organization_ids=await _closed_key_organizations(db, user))


@router.delete("/{key_id}")
async def delete_api_key(
    key_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Revoke an API key."""
    await api_key_service.delete_api_key(
        db, key_id, user, exclude_organization_ids=await _closed_key_organizations(db, user))
    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="api_key.revoked",
            user_id=user.id,
            resource_type="api_key",
            resource_id=key_id,
            request=request,
        )
    except Exception:
        pass
    return {"message": "API key revoked"}


