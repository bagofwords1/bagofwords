from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.user import User
from app.schemas.secret_schema import (
    MySecrets, SecretAccess, SecretAccessUpdate, SecretCreate, SecretPrincipal, SecretSchema,
    SecretUpdate, SecretUseSchema,
)
from app.services.secret_service import secret_service

router = APIRouter(tags=["secrets"])

# Authorization. Every route requires a workspace member (`view_reports` is a
# baseline permission every member holds; the decorator checks it). What a
# caller may do with one secret depends on that secret, so the per-secret
# checks run in the service (secret_service.require_manage): a personal secret
# is its owner's alone; an organization secret needs `manage_secrets`, a
# `manage` grant on it, or being its creator. Creating an organization secret
# needs `create_secrets`. No route returns a value.


async def _audit(db, organization, user, action: str, secret, request: Request, details: Optional[dict] = None):
    try:
        await audit_service.log(
            db=db, organization_id=str(organization.id), action=action, user_id=str(user.id),
            resource_type="secret", resource_id=str(secret.id),
            details={"name": secret.name, "scope": secret.scope, **(details or {})}, request=request,
        )
    except Exception:
        pass


@router.get("/secrets", response_model=List[SecretSchema])
@requires_permission("view_reports")
async def list_org_secrets(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The organization secrets the caller can edit."""
    return await secret_service.list_org(db, organization, current_user)


@router.get("/secrets/mine", response_model=MySecrets)
@requires_permission("view_reports")
async def my_secrets(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The caller's own secrets, and the organization's they may use."""
    return await secret_service.mine(db, organization, current_user)


@router.post("/secrets", response_model=SecretSchema)
@requires_permission("view_reports")
async def create_secret(
    data: SecretCreate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.create(db, organization, current_user, data)
    await _audit(db, organization, current_user, "secret.created", secret, request)
    return await secret_service.to_schema(db, secret, can_manage=True)


@router.get("/secrets/{secret_id}", response_model=SecretSchema)
@requires_permission("view_reports")
async def get_secret(
    secret_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    await secret_service.require_manage(db, organization, current_user, secret)
    return await secret_service.to_schema(db, secret, can_manage=True)


@router.put("/secrets/{secret_id}", response_model=SecretSchema)
@requires_permission("view_reports")
async def update_secret(
    secret_id: str,
    data: SecretUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    secret = await secret_service.update(db, organization, current_user, secret, data)
    fields = sorted(data.model_dump(exclude_unset=True).keys())
    await _audit(db, organization, current_user,
                 "secret.value_replaced" if "value" in fields else "secret.updated", secret, request,
                 {"fields": fields})
    return await secret_service.to_schema(db, secret, can_manage=True)


@router.delete("/secrets/{secret_id}")
@requires_permission("view_reports")
async def delete_secret(
    secret_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    await secret_service.delete(db, organization, current_user, secret)
    await _audit(db, organization, current_user, "secret.deleted", secret, request)
    return {"success": True}


@router.get("/secrets/{secret_id}/access", response_model=SecretAccess)
@requires_permission("view_reports")
async def get_secret_access(
    secret_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    await secret_service.require_manage(db, organization, current_user, secret)
    return await secret_service.get_access(db, organization, secret)


@router.get("/secrets/{secret_id}/access/candidates", response_model=List[SecretPrincipal])
@requires_permission("view_reports")
async def get_secret_access_candidates(
    secret_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    await secret_service.require_manage(db, organization, current_user, secret)
    return await secret_service.access_candidates(db, organization)


@router.put("/secrets/{secret_id}/access", response_model=SecretAccess)
@requires_permission("view_reports")
async def set_secret_access(
    secret_id: str,
    data: SecretAccessUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    access = await secret_service.set_access(db, organization, current_user, secret, data.grants)
    await _audit(db, organization, current_user, "secret.access_changed", secret, request,
                 {"grants": [g.model_dump(exclude={"name"}) for g in access.grants]})
    return access


@router.get("/secrets/{secret_id}/uses", response_model=List[SecretUseSchema])
@requires_permission("view_reports")
async def get_secret_uses(
    secret_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    secret = await secret_service.require(db, organization, secret_id)
    await secret_service.require_manage(db, organization, current_user, secret)
    return await secret_service.uses(db, organization, secret, limit)
