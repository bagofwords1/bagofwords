"""Dashboard folders (dashfold01): the tree, its sharing, and putting
dashboards in it. The rules live in services/dashboard_folders.py; every
route answers "not found" for a folder the caller holds no role on.

App users (members without the workspace) may read the folders shared with
them -- the list, a folder, its page -- and ask for access
(core/workspace_access._OPEN); everything else here is the workspace.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user, forbid_service_account_principal
from app.dependencies import get_async_db, get_current_organization
from app.models.organization import Organization
from app.models.user import User
from app.schemas.query_params import PageNumber
from app.services import dashboard_folders as folders

router = APIRouter(tags=["dashboard-folders"], dependencies=[Depends(forbid_service_account_principal)])

class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    parent_id: str | None = Field(None, min_length=36, max_length=36)
    description: str | None = Field(None, max_length=2000)


class FolderUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=160)
    description: str | None = Field(None, max_length=2000)


class FolderParent(BaseModel):
    parent_id: str | None = Field(None, min_length=36, max_length=36)
    # The mover saw who will newly see creator-run dashboards, and goes ahead.
    confirm_audience: bool = False


class FolderShare(BaseModel):
    user_id: str | None = Field(None, min_length=36, max_length=36)
    group_id: str | None = Field(None, min_length=36, max_length=36)
    role: Literal["view", "edit", "manage"]


class FolderShares(BaseModel):
    shares: list[FolderShare] = Field(default_factory=list, max_length=500)
    confirm_audience: bool = False


class FolderInheritance(BaseModel):
    limited_access: bool
    confirm_audience: bool = False


class FolderOrgAccess(BaseModel):
    org_access: Literal["none", "view"]
    confirm_audience: bool = False


class FolderOwner(BaseModel):
    user_id: str = Field(min_length=36, max_length=36)
    confirm_audience: bool = False


class FolderAccessRequest(BaseModel):
    note: str | None = Field(None, max_length=500)


class DashboardFolderMove(BaseModel):
    folder_id: str | None = Field(None, min_length=36, max_length=36)
    # The mover saw who will see the creator's data, and goes ahead.
    confirm_audience: bool = False


@router.get("/dashboard-folders")
async def list_folders(
    parent_id: str | None = Query(None, max_length=36),
    scope: Literal["my", "shared"] = Query("my", description="Without parent_id: my tree's top, or Shared's"),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.list_folders(db, user, organization, parent_id=parent_id, scope=scope)


# Before /dashboard-folders/{folder_id}: "tree" is never taken for an id.
@router.get("/dashboard-folders/tree")
async def folder_tree(
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Every folder the caller may put things in, with its path."""
    return await folders.folder_tree(db, user, organization)


@router.post("/dashboard-folders", status_code=201)
async def create_folder(
    body: FolderCreate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.create_folder(db, user, organization, name=body.name, parent_id=body.parent_id,
                                       description=body.description)


@router.get("/dashboard-folders/{folder_id}")
async def get_folder(
    folder_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.get_folder(db, user, organization, folder_id)


@router.patch("/dashboard-folders/{folder_id}")
async def update_folder(
    folder_id: str,
    body: FolderUpdate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.update_folder(db, user, organization, folder_id, name=body.name,
                                       description=body.description,
                                       description_set="description" in body.model_fields_set)


@router.put("/dashboard-folders/{folder_id}/parent")
async def move_folder(
    folder_id: str,
    body: FolderParent,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.move_folder(db, user, organization, folder_id, body.parent_id,
                                     confirm_audience=body.confirm_audience)


@router.delete("/dashboard-folders/{folder_id}")
async def delete_folder(
    folder_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.delete_folder(db, user, organization, folder_id)


@router.get("/dashboard-folders/{folder_id}/shares")
async def get_shares(
    folder_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.sharing(db, user, organization, folder_id)


@router.put("/dashboard-folders/{folder_id}/shares")
async def set_shares(
    folder_id: str,
    body: FolderShares,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.set_shares(db, user, organization, folder_id,
                                    [s.model_dump() for s in body.shares], confirm_audience=body.confirm_audience)


@router.put("/dashboard-folders/{folder_id}/inheritance")
async def set_inheritance(
    folder_id: str,
    body: FolderInheritance,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.set_inheritance(db, user, organization, folder_id, limited=body.limited_access,
                                         confirm_audience=body.confirm_audience)


@router.put("/dashboard-folders/{folder_id}/org-access")
async def set_org_access(
    folder_id: str,
    body: FolderOrgAccess,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """General access: everyone in the organization may view it, or only the people listed."""
    return await folders.set_org_access(db, user, organization, folder_id, body.org_access,
                                        confirm_audience=body.confirm_audience)


@router.put("/dashboard-folders/{folder_id}/owner")
async def transfer_folder(
    folder_id: str,
    body: FolderOwner,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.transfer_folder(db, user, organization, folder_id, body.user_id,
                                         confirm_audience=body.confirm_audience)


@router.get("/dashboard-folders/{folder_id}/audience")
async def folder_audience(
    folder_id: str,
    artifact_id: str | None = Query(None, max_length=36),
    from_folder_id: str | None = Query(None, max_length=36, description="Moving a folder: where it is now"),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Who a dashboard put in this folder would reach, for the confirmation."""
    return await folders.audience(db, user, organization, folder_id, artifact_id, from_folder_id=from_folder_id)


@router.get("/dashboard-folders/{folder_id}/items")
async def folder_items(
    folder_id: str,
    page: PageNumber = 1,
    limit: int = Query(60, ge=1, le=100),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The folder's page: its subfolders and the published dashboards in it."""
    return await folders.folder_items(db, user, organization, folder_id, page=page, limit=limit)


@router.post("/dashboard-folders/{folder_id}/access-requests")
async def request_folder_access(
    folder_id: str,
    body: FolderAccessRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await folders.request_access(db, user, organization, folder_id, body.note)


@router.put("/artifacts/{dashboard_id}/folder")
async def move_dashboard(
    dashboard_id: str,
    body: DashboardFolderMove,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Put a dashboard in a folder (`folder_id`), or take it out (null)."""
    return await folders.move_dashboard(db, user, organization, dashboard_id, body.folder_id,
                                        confirm_audience=body.confirm_audience)
