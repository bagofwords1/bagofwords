from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.user import User
from app.schemas.harness_schema import (
    HarnessAccess, HarnessAccessUpdate, HarnessAvailable, HarnessCatalog,
    HarnessCreate, HarnessDecisionCreate, HarnessDecisionOverride, HarnessDecisions, HarnessDecisionSchema,
    HarnessDecisionUpdate, HarnessOrgDefault, HarnessOrgDefaultUpdate, HarnessPrincipal, HarnessSchema, HarnessUpdate,
)
from app.services.harness_decision_service import harness_decision_service
from app.services.harness_service import harness_service

router = APIRouter(tags=["harnesses"])

# Authorization. Every route requires a workspace member (`view_reports` is
# a baseline permission every member holds; the decorator checks it).
# What a caller may do with one harness depends on that harness, so the
# per-harness checks run in the service (harness_service.require_manage,
# can_pick): the organization permission `manage_harnesses`, a `manage` grant
# on the harness, or being its creator. Creating needs `create_harnesses`.


async def _audit(db, organization, user, action: str, harness, request: Request, details: Optional[dict] = None):
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=action, user_id=user.id,
            resource_type="harness", resource_id=str(harness.id),
            details={"name": harness.name, **(details or {})}, request=request,
        )
    except Exception:
        pass


@router.get("/harnesses", response_model=List[HarnessSchema])
@requires_permission("view_reports")
async def list_harnesses(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The harnesses the caller can edit."""
    return await harness_service.list_manageable(db, organization, current_user)


@router.get("/harnesses/available", response_model=HarnessAvailable)
@requires_permission("view_reports")
async def available_harnesses(
    data_source_ids: Optional[str] = Query(
        default=None, description="Comma-separated ids of the conversation's selected agents; empty = none selected."),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """What the prompt box offers: the harnesses the caller may pick for a
    conversation with these agents, and the one that runs when none is picked."""
    ids = [i.strip() for i in (data_source_ids or "").split(",") if i.strip()]
    return await harness_service.available(db, organization, current_user, ids)


@router.get("/harnesses/default", response_model=HarnessOrgDefault)
@requires_permission("view_reports")
async def get_org_default_harness(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The organization default: the base values every harness starts from,
    and the settings locked for all of them."""
    return await harness_service.org_default(db, organization, current_user)


@router.put("/harnesses/default", response_model=HarnessOrgDefault)
@requires_permission("manage_settings")
async def update_org_default_harness(
    data: HarnessOrgDefaultUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    result = await harness_service.update_org_default(db, organization, current_user, data)
    try:
        await audit_service.log(
            db=db, organization_id=str(organization.id), action="harness.default_updated",
            user_id=str(current_user.id), resource_type="harness", resource_id=None,
            details={"settings": sorted(data.config), "locked": data.locked}, request=request,
        )
    except Exception:
        pass
    return result


@router.get("/harnesses/catalog", response_model=HarnessCatalog)
@requires_permission("view_reports")
async def harness_catalog(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The settings a harness can change, with the organization's values."""
    return await harness_service.catalog(db, organization)


@router.post("/harnesses", response_model=HarnessSchema)
@requires_permission(["create_harnesses", "manage_harnesses"])
async def create_harness(
    data: HarnessCreate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.create(db, organization, current_user, data)
    await _audit(db, organization, current_user, "harness.created", harness, request)
    return harness_service.to_schema(harness, can_manage=True)


@router.get("/harnesses/{harness_id}", response_model=HarnessSchema)
@requires_permission("view_reports")
async def get_harness(
    harness_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    await harness_service.require_manage(db, organization, current_user, harness)
    out = harness_service.to_schema(harness, can_manage=True)
    out.app_count = await harness_service.app_count(db, organization, harness.id)
    return out


@router.put("/harnesses/{harness_id}", response_model=HarnessSchema)
@requires_permission("view_reports")
async def update_harness(
    harness_id: str,
    data: HarnessUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    harness = await harness_service.update(db, organization, current_user, harness, data)
    await _audit(db, organization, current_user, "harness.updated", harness, request,
                 {"fields": sorted(data.model_dump(exclude_unset=True).keys())})
    return harness_service.to_schema(harness, can_manage=True)


@router.delete("/harnesses/{harness_id}")
@requires_permission("view_reports")
async def delete_harness(
    harness_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    await harness_service.delete(db, organization, current_user, harness)
    await _audit(db, organization, current_user, "harness.deleted", harness, request)
    return {"success": True}


@router.get("/harnesses/{harness_id}/access", response_model=HarnessAccess)
@requires_permission("view_reports")
async def get_harness_access(
    harness_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    await harness_service.require_manage(db, organization, current_user, harness)
    return await harness_service.get_access(db, organization, harness)


@router.get("/harnesses/{harness_id}/access/candidates", response_model=List[HarnessPrincipal])
@requires_permission("view_reports")
async def get_harness_access_candidates(
    harness_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    await harness_service.require_manage(db, organization, current_user, harness)
    return await harness_service.access_candidates(db, organization)


@router.put("/harnesses/{harness_id}/access", response_model=HarnessAccess)
@requires_permission("view_reports")
async def set_harness_access(
    harness_id: str,
    data: HarnessAccessUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    harness = await harness_service.require(db, organization, harness_id)
    access = await harness_service.set_access(db, organization, current_user, harness, data.grants)
    await _audit(db, organization, current_user, "harness.access_changed", harness, request,
                 {"grants": [g.model_dump(exclude={"name"}) for g in access.grants]})
    return access


# ── custom decisions ─────────────────────────────────────────────────────
# `harness_id` is a harness, or "default" for the organization's own. Who may
# change what is checked in harness_decision_service: `manage_settings` for
# the organization's, the harness's editors for a harness's.

async def _audit_decision(db, organization, user, action: str, decision_id: str, request: Request, details: dict):
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=action, user_id=user.id,
            resource_type="harness_decision", resource_id=str(decision_id), details=details, request=request,
        )
    except Exception:
        pass


@router.get("/harnesses/{harness_id}/decisions", response_model=HarnessDecisions)
@requires_permission("view_reports")
async def list_harness_decisions(
    harness_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    return await harness_decision_service.list(db, organization, current_user, harness_id.strip())


@router.post("/harnesses/{harness_id}/decisions", response_model=HarnessDecisionSchema)
@requires_permission("view_reports")
async def create_harness_decision(
    harness_id: str,
    data: HarnessDecisionCreate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    created = await harness_decision_service.create(db, organization, current_user, harness_id.strip(), data)
    await _audit_decision(db, organization, current_user, "harness.decision_created", created.id, request,
                          {"harness_id": harness_id, "question": created.question, "action": created.action})
    return created


@router.put("/harnesses/decisions/{decision_id}", response_model=HarnessDecisionSchema)
@requires_permission("view_reports")
async def update_harness_decision(
    decision_id: str,
    data: HarnessDecisionUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    updated = await harness_decision_service.update(db, organization, current_user, decision_id.strip(), data)
    await _audit_decision(db, organization, current_user, "harness.decision_updated", updated.id, request,
                          {"question": updated.question, "action": updated.action, "locked": updated.is_locked})
    return updated


@router.delete("/harnesses/decisions/{decision_id}")
@requires_permission("view_reports")
async def delete_harness_decision(
    decision_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    row = await harness_decision_service.delete(db, organization, current_user, decision_id.strip())
    await _audit_decision(db, organization, current_user, "harness.decision_deleted", row.id, request,
                          {"question": row.question})
    return {"success": True}


@router.put("/harnesses/{harness_id}/decisions/{decision_id}/override", response_model=HarnessDecisionSchema)
@requires_permission("view_reports")
async def override_harness_decision(
    harness_id: str,
    decision_id: str,
    data: HarnessDecisionOverride,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """What this harness does with one of the organization's decisions."""
    result = await harness_decision_service.set_override(
        db, organization, current_user, harness_id.strip(), decision_id.strip(), data)
    await _audit_decision(db, organization, current_user, "harness.decision_overridden", result.id, request,
                          {"harness_id": harness_id, "action": data.action})
    return result
