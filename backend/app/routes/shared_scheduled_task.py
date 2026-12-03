"""Shared scheduled tasks: an admin publishes, each person turns it on for themselves.

See app/services/shared_scheduled_task_service.py.
"""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.user import User
from app.schemas.scheduled_prompt_schema import (
    ScheduledPromptSchema,
    ScheduledPromptUpdate,
    SharedScheduledTaskCreate,
    SharedScheduledTaskDuplicate,
    SharedScheduledTaskEnrollmentUpdate,
    SharedScheduledTaskUpdate,
)
from app.services.shared_scheduled_task_service import shared_scheduled_task_service as service

router = APIRouter()


async def _audit(db, organization, user, action, task_id, request, details=None):
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=action, user_id=user.id,
            resource_type="shared_scheduled_task", resource_id=task_id,
            details=details or {}, request=request,
        )
    except Exception:
        pass


@router.get("/shared-scheduled-tasks")
async def list_shared_scheduled_tasks(
    view: str = Query("shared_with_me", pattern="^(mine|shared_with_me)$"),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """``mine``: the shared tasks the caller published. ``shared_with_me``:
    those someone else shared with them. Each with the caller's own on/off
    state and time."""
    return {"tasks": await service.list_for_user(db, current_user, organization, view=view)}


@router.post("/shared-scheduled-tasks")
async def create_shared_scheduled_task(
    body: SharedScheduledTaskCreate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    task = await service.create(db, body, current_user, organization)
    await _audit(db, organization, current_user, "shared_scheduled_task.created", task.id, request,
                 {"visibility": task.visibility, "cron": task.cron_schedule})
    return await service.describe_for(db, task, current_user)


@router.post("/shared-scheduled-tasks/from-task/{scheduled_prompt_id}")
async def share_existing_scheduled_task(
    scheduled_prompt_id: str,
    body: SharedScheduledTaskCreate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Share one of the caller's own scheduled tasks; it keeps running for them."""
    task = await service.share_existing(db, scheduled_prompt_id, body, current_user, organization)
    await _audit(db, organization, current_user, "shared_scheduled_task.created", task.id, request,
                 {"visibility": task.visibility, "cron": task.cron_schedule,
                  "from_scheduled_prompt_id": scheduled_prompt_id})
    return await service.describe_for(db, task, current_user)


@router.put("/shared-scheduled-tasks/{task_id}")
async def update_shared_scheduled_task(
    task_id: str,
    body: SharedScheduledTaskUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    task = await service.update(db, task_id, body, current_user, organization)
    await _audit(db, organization, current_user, "shared_scheduled_task.updated", task_id, request,
                 {"fields": sorted(body.model_fields_set)})
    return await service.describe_for(db, task, current_user)


@router.delete("/shared-scheduled-tasks/{task_id}", status_code=204)
async def delete_shared_scheduled_task(
    task_id: str,
    request: Request,
    owner_copy: str = Query("delete", pattern="^(delete|keep)$"),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Stop the task for everyone. ``owner_copy=keep`` stops sharing instead:
    the caller's own copy goes back to being their ordinary task."""
    await service.delete(db, task_id, current_user, organization, owner_copy=owner_copy)
    await _audit(db, organization, current_user, "shared_scheduled_task.deleted", task_id, request,
                 {"owner_copy": owner_copy})


@router.post("/shared-scheduled-tasks/{task_id}/stop-sharing", response_model=ScheduledPromptSchema)
async def stop_sharing_scheduled_task(
    task_id: str,
    body: ScheduledPromptUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Back to "only me": the caller's copy becomes their ordinary task with
    the body's edits applied, and the task stops for everyone else — or, if
    the edits are refused, nothing changes."""
    sp = await service.stop_sharing(db, task_id, body, current_user, organization)
    await _audit(db, organization, current_user, "shared_scheduled_task.deleted", task_id, request,
                 {"owner_copy": "keep", "scheduled_prompt_id": str(sp.id)})
    return sp


@router.put("/shared-scheduled-tasks/{task_id}/enrollment")
async def set_shared_scheduled_task_enrollment(
    task_id: str,
    body: SharedScheduledTaskEnrollmentUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Turn the task on/off for the caller, or set their own time of day.
    Runs execute as the caller."""
    return await service.set_enrollment(db, task_id, body, current_user, organization)


@router.post("/shared-scheduled-tasks/{task_id}/duplicate", response_model=ScheduledPromptSchema)
async def duplicate_shared_scheduled_task(
    task_id: str,
    body: SharedScheduledTaskDuplicate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Make an ordinary task of my own from a shared task (off until I turn it on)."""
    sp = await service.duplicate(db, task_id, body, current_user, organization)
    await _audit(db, organization, current_user, "shared_scheduled_task.duplicated", task_id, request,
                 {"scheduled_prompt_id": str(sp.id), "stop_shared": body.stop_shared})
    return sp
