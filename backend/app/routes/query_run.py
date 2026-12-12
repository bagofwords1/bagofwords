"""Stop a run started from the query editor or a preview.

See ``app/services/query_run_service.py``. A run is named by the browser
(``X-Query-Run-Id`` on the request that runs it); only its own user can stop
it, and a run that is not theirs, unknown or already over answers
``not_running`` without saying which.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.dependencies import get_async_db, get_current_organization
from app.models.organization import Organization
from app.models.user import User
from app.services import query_run_service
from app.ee.audit.service import audit_service

router = APIRouter(prefix="/query-runs", tags=["query-runs"])


def query_run_id(
    x_query_run_id: Optional[str] = Header(None, alias=query_run_service.RUN_ID_HEADER),
) -> Optional[str]:
    """The run id a request names (``X-Query-Run-Id``), if any."""
    return query_run_service.parse_run_id(x_query_run_id)


@router.post("/{run_id}/stop")
async def stop_query_run(
    run_id: str,
    request: Request,
    user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Stop one of the caller's own runs. ``status``: ``stopping`` (the run
    is being stopped: its request answers ``409 query.run_stopped``) or
    ``not_running``."""
    run_id = query_run_service.parse_run_id(run_id)
    status = await query_run_service.stop(
        run_id, user_id=str(user.id), organization_id=str(organization.id),
    )
    if status == "stopping":
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id), action="query.run_stopped",
                user_id=str(user.id), resource_type="query_run", resource_id=run_id,
                request=request,
            )
        except Exception:
            pass
    return {"id": run_id, "status": status}
