"""Shared triggers and handing automations to a new owner.

/triggers/{id}/sharing        the owner (a full admin) opens a trigger to people
/shared-triggers              what is shared with me, my switch, my runs
/automation-transfers         ask someone to take over a trigger or a shared
                              scheduled task; they accept or decline

People a trigger is shared with only ever get its description: never its URL,
secret or captured events. See app/services/trigger_sharing_service.py.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.user import User
from app.schemas.query_params import PageNumber
from app.schemas.webhook_schema import (
    AutomationTransferCreate, TriggerEnrollmentUpdate, TriggerRunListResponse, TriggerSharingUpdate,
)
from app.services.automation_transfer_service import automation_transfer_service
from app.services.trigger_sharing_service import trigger_sharing_service

router = APIRouter()


async def _audit(db, organization, user, action, resource_type, resource_id, details, request):
    try:
        await audit_service.log(db=db, organization_id=organization.id, action=action, user_id=user.id,
                                resource_type=resource_type, resource_id=resource_id, details=details,
                                request=request)
    except Exception:
        pass


@router.get("/triggers/{trigger_id}/sharing")
async def get_trigger_sharing(trigger_id: str, current_user: User = Depends(current_user),
                              db: AsyncSession = Depends(get_async_db),
                              organization: Organization = Depends(get_current_organization)):
    return await trigger_sharing_service.get_sharing(db, trigger_id, current_user, organization)


@router.put("/triggers/{trigger_id}/sharing")
async def set_trigger_sharing(trigger_id: str, body: TriggerSharingUpdate, request: Request,
                              current_user: User = Depends(current_user),
                              db: AsyncSession = Depends(get_async_db),
                              organization: Organization = Depends(get_current_organization)):
    out = await trigger_sharing_service.set_sharing(db, trigger_id, body, current_user, organization)
    await _audit(db, organization, current_user, "trigger.sharing_updated", "webhook", trigger_id,
                 {"visibility": body.visibility, "user_ids": out["user_ids"], "group_ids": out["group_ids"]},
                 request)
    return out


@router.get("/shared-triggers")
async def list_shared_triggers(current_user: User = Depends(current_user),
                               db: AsyncSession = Depends(get_async_db),
                               organization: Organization = Depends(get_current_organization)):
    return {"triggers": await trigger_sharing_service.list_shared_with_me(db, current_user, organization)}


@router.put("/shared-triggers/{trigger_id}/enrollment")
async def set_shared_trigger_enrollment(trigger_id: str, body: TriggerEnrollmentUpdate, request: Request,
                                        current_user: User = Depends(current_user),
                                        db: AsyncSession = Depends(get_async_db),
                                        organization: Organization = Depends(get_current_organization)):
    out = await trigger_sharing_service.set_enrollment(db, trigger_id, body, current_user, organization)
    if body.is_active is not None:
        await _audit(db, organization, current_user,
                     "shared_trigger.turned_on" if body.is_active else "shared_trigger.turned_off",
                     "webhook", trigger_id, {}, request)
    return out


@router.get("/shared-triggers/{trigger_id}/runs", response_model=TriggerRunListResponse)
async def list_my_shared_trigger_runs(trigger_id: str, page: PageNumber = 1,
                                      limit: int = Query(20, ge=1, le=100),
                                      current_user: User = Depends(current_user),
                                      db: AsyncSession = Depends(get_async_db),
                                      organization: Organization = Depends(get_current_organization)):
    return await trigger_sharing_service.my_runs(db, trigger_id, current_user, organization, page, limit)


@router.post("/automation-transfers")
async def request_transfer(body: AutomationTransferCreate, request: Request,
                           current_user: User = Depends(current_user),
                           db: AsyncSession = Depends(get_async_db),
                           organization: Organization = Depends(get_current_organization)):
    out = await automation_transfer_service.request(db, body, current_user, organization)
    await _audit(db, organization, current_user, "automation.transfer_requested", body.automation_type,
                 body.automation_id, {"transfer_id": out["id"], "to_user_id": body.to_user_id,
                                      "rotate_secret": out["rotate_secret"]}, request)
    return out


@router.get("/automation-transfers")
async def list_transfers(direction: Literal["incoming", "outgoing"] = "incoming",
                         current_user: User = Depends(current_user),
                         db: AsyncSession = Depends(get_async_db),
                         organization: Organization = Depends(get_current_organization)):
    return {"transfers": await automation_transfer_service.list_for(db, current_user, organization, direction)}


@router.post("/automation-transfers/{transfer_id}/{action}")
async def decide_transfer(transfer_id: str, action: Literal["accept", "decline", "cancel"], request: Request,
                          current_user: User = Depends(current_user),
                          db: AsyncSession = Depends(get_async_db),
                          organization: Organization = Depends(get_current_organization)):
    fn = getattr(automation_transfer_service, action)
    out = await fn(db, transfer_id, current_user, organization)
    await _audit(db, organization, current_user, f"automation.transfer_{out['status']}", out["automation_type"],
                 out["automation_id"], {"transfer_id": transfer_id, "from_user_id": out["from_user_id"],
                                        "to_user_id": out["to_user_id"], "dropped": out["dropped"]}, request)
    return out
