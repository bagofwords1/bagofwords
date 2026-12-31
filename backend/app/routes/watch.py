"""Watches: a query checked on a schedule against a rule. See app/services/watch_service.py."""
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.user import User
from app.schemas.watch_schema import (
    WatchCreate, WatchDuplicate, WatchPreviewRequest, WatchRunPrompt, WatchSharing, WatchTurnOn, WatchUpdate,
)
from app.services import watch_runner
from app.services.shared_watch_service import shared_watch_service
from app.services.watch_service import watch_service

router = APIRouter(prefix="/watches", tags=["watches"])


async def _audit(db, organization, user, action, watch_id, request, details=None):
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=f"watch.{action}", user_id=user.id,
            resource_type="watch", resource_id=str(watch_id), details=details or {}, request=request)
    except Exception:
        pass


@router.get("")
async def list_watches(everyone: bool = Query(False), current_user: User = Depends(current_user),
                       db: AsyncSession = Depends(get_async_db),
                       organization: Organization = Depends(get_current_organization)):
    """The caller's watches and the shared ones they have not turned on.
    ``everyone``: other people's, for a full admin, without their values."""
    return await watch_service.list(db, current_user, organization, everyone=everyone)


@router.post("/preview")
@requires_permission('create_reports')
async def preview_watch(body: WatchPreviewRequest, current_user: User = Depends(current_user),
                        db: AsyncSession = Depends(get_async_db),
                        organization: Organization = Depends(get_current_organization)):
    return await watch_service.preview(db, body, current_user, organization)


@router.post("")
@requires_permission('create_reports')
async def create_watch(body: WatchCreate, request: Request, current_user: User = Depends(current_user),
                       db: AsyncSession = Depends(get_async_db),
                       organization: Organization = Depends(get_current_organization)):
    w = await watch_service.create(db, body, current_user, organization)
    await _audit(db, organization, current_user, "created", w.id, request, {"title": w.title, "action": w.action})
    return await watch_service.describe(db, w, current_user, organization)


@router.post("/shared/{shared_id}/turn-on")
@requires_permission('create_reports')
async def turn_on_shared_watch(shared_id: str, body: WatchTurnOn, request: Request,
                               current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                               organization: Organization = Depends(get_current_organization)):
    """The caller's own copy of a shared watch. It checks as them."""
    w = await shared_watch_service.turn_on(db, shared_id, body, current_user, organization)
    await _audit(db, organization, current_user, "turned_on", w.id, request, {"shared_watch_id": shared_id})
    return await watch_service.describe(db, w, current_user, organization)


@router.get("/{watch_id}")
async def get_watch(watch_id: str, current_user: User = Depends(current_user),
                    db: AsyncSession = Depends(get_async_db),
                    organization: Organization = Depends(get_current_organization)):
    w = await watch_service.get(db, watch_id, current_user, organization)
    return await watch_service.describe(db, w, current_user, organization)


@router.get("/{watch_id}/checks")
async def list_watch_checks(watch_id: str, limit: int = Query(200, ge=1, le=1000),
                            current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                            organization: Organization = Depends(get_current_organization)):
    return {"checks": await watch_service.checks(db, watch_id, current_user, organization, limit)}


@router.patch("/{watch_id}")
async def update_watch(watch_id: str, body: WatchUpdate, request: Request,
                       current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                       organization: Organization = Depends(get_current_organization)):
    w = await watch_service.update(db, watch_id, body, current_user, organization)
    fields = sorted(body.model_fields_set - {"seen"})
    if fields:
        action = {True: "resumed", False: "paused"}.get(body.is_active, "updated") if fields == ["is_active"] else "updated"
        await _audit(db, organization, current_user, action, w.id, request, {"title": w.title, "fields": fields})
    return await watch_service.describe(db, w, current_user, organization)


@router.delete("/{watch_id}", status_code=204)
async def delete_watch(watch_id: str, request: Request, current_user: User = Depends(current_user),
                       db: AsyncSession = Depends(get_async_db),
                       organization: Organization = Depends(get_current_organization)):
    w = await watch_service.delete(db, watch_id, current_user, organization)
    await _audit(db, organization, current_user, "deleted", watch_id, request, {"title": w.title})


@router.post("/{watch_id}/start")
@requires_permission('create_reports')
async def start_watch(watch_id: str, request: Request, current_user: User = Depends(current_user),
                      db: AsyncSession = Depends(get_async_db),
                      organization: Organization = Depends(get_current_organization)):
    """"Start watching" on a watch proposed in chat."""
    w = await watch_service.start(db, watch_id, current_user, organization)
    await _audit(db, organization, current_user, "created", w.id, request, {"title": w.title, "from_chat": True})
    return await watch_service.describe(db, w, current_user, organization)


@router.post("/{watch_id}/pause")
async def pause_watch(watch_id: str, request: Request, current_user: User = Depends(current_user),
                      db: AsyncSession = Depends(get_async_db),
                      organization: Organization = Depends(get_current_organization)):
    """A full admin pauses someone else's watch."""
    w = await watch_service.admin_pause(db, watch_id, current_user, organization)
    await _audit(db, organization, current_user, "paused", w.id, request, {"title": w.title, "by_admin": True})
    return await watch_service.describe(db, w, current_user, organization)


@router.post("/{watch_id}/check")
async def check_watch_now(watch_id: str, current_user: User = Depends(current_user),
                          db: AsyncSession = Depends(get_async_db),
                          organization: Organization = Depends(get_current_organization)):
    from app.services.watch_service import require_enabled
    await require_enabled(db, organization)
    w = await watch_service.get(db, watch_id, current_user, organization)
    # The check has sessions of its own: let go of this one's snapshot.
    await db.commit()
    if not await watch_runner.check_watch(str(w.id), manual=True):
        raise AppError(ErrorCode.WATCH_BUSY, "This watch is paused or being checked now", status_code=409)
    await db.refresh(w)
    return await watch_service.describe(db, w, current_user, organization)


@router.post("/{watch_id}/run-prompt")
@requires_permission('create_reports')
async def run_watch_prompt(watch_id: str, request: Request, body: Optional[WatchRunPrompt] = None, current_user: User = Depends(current_user),
                           db: AsyncSession = Depends(get_async_db),
                           organization: Organization = Depends(get_current_organization)):
    """Start the prompt of the latest trip, once, as the caller. Returns the
    new session as soon as it exists; the run goes on in the background."""
    from app.core.fire_and_forget import spawn
    from app.models.watch import ACTION_PROMPT

    w = await watch_service.get(db, watch_id, current_user, organization)
    if w.action != ACTION_PROMPT or not w.trip_check_id:
        raise AppError.bad_request(ErrorCode.WATCH_NOT_TRIPPED, "This watch has not tripped")
    wid, trip = str(w.id), str(w.trip_check_id)
    if body is not None and body.trip_check_id and body.trip_check_id != trip:
        raise AppError(ErrorCode.WATCH_TRIP_OVER, "This watch has tripped again since", status_code=409)
    await db.commit()
    if not await watch_runner.claim_prompt(wid, trip):
        raise AppError(ErrorCode.WATCH_PROMPT_STARTED, "The prompt already ran for this trip", status_code=409)
    ready = asyncio.get_running_loop().create_future()
    spawn(watch_runner.run_prompt(wid, trip, report_ready=ready))
    await _audit(db, organization, current_user, "prompt_run", wid, request)
    done, _ = await asyncio.wait({ready}, timeout=20)
    # Not there yet (other prompts are ahead of it): the inbox links to it.
    return {"report_id": ready.result() if done and ready.exception() is None else None}


@router.put("/{watch_id}/sharing")
async def share_watch(watch_id: str, body: WatchSharing, request: Request,
                      current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                      organization: Organization = Depends(get_current_organization)):
    w = await shared_watch_service.set_sharing(db, watch_id, body, current_user, organization)
    await _audit(db, organization, current_user, "shared", w.id, request,
                 {"visibility": body.visibility, "people": len(body.user_ids), "groups": len(body.group_ids)})
    return await watch_service.describe(db, w, current_user, organization)


@router.post("/{watch_id}/duplicate")
@requires_permission('create_reports')
async def duplicate_watch(watch_id: str, body: WatchDuplicate, request: Request,
                          current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                          organization: Organization = Depends(get_current_organization)):
    w = await shared_watch_service.duplicate(db, watch_id, body, current_user, organization)
    await _audit(db, organization, current_user, "duplicated", w.id, request, {"from_watch_id": watch_id})
    return await watch_service.describe(db, w, current_user, organization)
