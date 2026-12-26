import os
import hashlib
from io import BytesIO

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from typing import Optional
from pydantic import BaseModel, Field
from PIL import Image

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.models.membership import Membership
from app.models.organization import Organization
from app.core.auth import current_user
from app.dependencies import get_async_db, get_current_organization, release_request_db
from app.schemas.user_profile_schema import UserProfileSchema
from app.schemas.organization_schema import (
    MEMBERSHIP_NOTE_MAX_LENGTH,
    MyAccessSchema,
)
from app.services.organization_service import OrganizationService
from app.services.llm_service import LLMService
from app.services.data_source_service import DataSourceService

router = APIRouter(tags=["users"])
organization_service = OrganizationService()
llm_service = LLMService()
data_source_service = DataSourceService()


class UserInstructionsSchema(BaseModel):
    # The current user's per-organization note (membership.note). Surfaced to
    # the AI planner, so we reuse the same length cap as the members admin UI.
    note: Optional[str] = Field(default=None, max_length=MEMBERSHIP_NOTE_MAX_LENGTH)
    # Read-only: job info synced from the org's identity provider (Entra ID).
    # Shown to the user so they can see what the agent knows about them. Written
    # only by the login-time sync, never editable here.
    profile_attributes: Optional[dict] = None


async def _get_current_membership(
    db: AsyncSession, user: User, organization: Organization
) -> Optional[Membership]:
    result = await db.execute(
        select(Membership).where(
            Membership.user_id == user.id,
            Membership.organization_id == organization.id,
            Membership.deleted_at.is_(None),
        )
    )
    return result.scalars().first()

@router.get("/users/whoami", response_model=UserProfileSchema)
async def get_user_profile(current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db)):
    # Fetch organizations for the current user
    organizations = await organization_service.get_user_organizations(db, current_user)

    # Convert current_user to a dictionary
    user_data = current_user.dict() if hasattr(current_user, 'dict') else vars(current_user)

    # Build the (detached-safe) response, then release the pooled DB connection
    # before FastAPI serializes/sends it — whoami runs on every navigation, so
    # holding the connection through serialization is a real pool cost.
    from app.core.instance_admin import can_create_additional_organization, is_instance_settings_admin
    payload = UserProfileSchema(
        **user_data,
        organizations=organizations,
        can_create_organization=can_create_additional_organization(current_user),
        is_instance_settings_admin=await is_instance_settings_admin(db, current_user),
    )
    await release_request_db(db)
    return payload


@router.get("/users/me/instructions", response_model=UserInstructionsSchema)
async def get_my_instructions(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the current user's custom instructions (their membership note)
    for the active organization. Memory lives at /users/me/memory."""
    membership = await _get_current_membership(db, current_user, organization)
    return UserInstructionsSchema(
        note=membership.note if membership else None,
        profile_attributes=(membership.profile_attributes if membership else None) or None,
    )


@router.put("/users/me/instructions", response_model=UserInstructionsSchema)
async def update_my_instructions(
    payload: UserInstructionsSchema,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Update the current user's custom instructions for the active
    organization. Self-service: a user can always edit their own note
    regardless of role; an empty value clears it."""
    membership = await _get_current_membership(db, current_user, organization)
    if not membership:
        raise HTTPException(status_code=404, detail="Membership not found")

    note = (payload.note or "").strip()
    membership.note = note or None
    await db.commit()
    return UserInstructionsSchema(note=membership.note)


@router.get("/users/me/access", response_model=MyAccessSchema)
async def get_my_access(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """The current user's own roles and groups in the active organization, for
    Account Settings. Self-service: listing groups org-wide needs member
    management rights, seeing your own does not."""
    return await organization_service.get_user_access(db, organization, current_user)


# Hard cap on group names in the viewer payload. The payload rides into every
# artifact render AND into the sandbox prompt's mental model — an IdP-synced
# org can carry hundreds of groups per user, which would eat context for no
# rendering value. Alphabetical order keeps the truncation deterministic.
VIEWER_CONTEXT_MAX_GROUPS = 20


class ViewerContextSchema(BaseModel):
    # Identity payload injected into artifact iframes as ARTIFACT_DATA.current_user.
    # Deliberately minimal: identity + org role + IdP-synced profile attributes.
    # Membership secrets/preferences (invite_token, note, memory, default_*)
    # must never be added here — this object reaches LLM-generated sandbox code.
    id: str
    name: Optional[str] = None
    email: Optional[str] = None
    image_url: Optional[str] = None
    # None when the viewer has no membership in the active organization.
    role: Optional[str] = None
    profile_attributes: Optional[dict] = None
    # Org group NAMES (not ids/external ids), alphabetical, capped at
    # VIEWER_CONTEXT_MAX_GROUPS. Empty list when the user is in none.
    groups: list[str] = []


async def _resolve_viewer_groups(
    db: AsyncSession, user_id: str, organization_id: str
) -> list[str]:
    """Group names for the viewer payload: alphabetical, capped."""
    from app.models.group import Group
    from app.models.group_membership import GroupMembership

    result = await db.execute(
        select(Group.name)
        .join(GroupMembership, GroupMembership.group_id == Group.id)
        .where(
            GroupMembership.user_id == str(user_id),
            Group.organization_id == str(organization_id),
        )
        .order_by(Group.name)
        .limit(VIEWER_CONTEXT_MAX_GROUPS)
    )
    return [r[0] for r in result.all()]


@router.get("/users/me/viewer_context", response_model=ViewerContextSchema)
async def get_my_viewer_context(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Canonical viewer identity for artifact rendering (ARTIFACT_DATA.current_user).

    All artifact host surfaces (ArtifactFrame, /r/[id]) fetch this one shape;
    anonymous viewers never reach it (401) and render with current_user=null."""
    return await viewer_context(db, current_user, organization)


async def viewer_context(db: AsyncSession, user: User, organization: Organization) -> ViewerContextSchema:
    """The viewer payload for ``user`` in ``organization`` (also what an
    embedded artifact's session reports, app/routes/embed.py)."""
    membership = await _get_current_membership(db, user, organization)
    return ViewerContextSchema(
        id=str(user.id),
        name=user.name,
        email=user.email,
        image_url=user.image_url,
        role=membership.role if membership else None,
        profile_attributes=(membership.profile_attributes if membership else None) or None,
        groups=await _resolve_viewer_groups(db, str(user.id), str(organization.id)),
    )


@router.get("/users/{user_id}/viewer_context", response_model=ViewerContextSchema)
async def get_member_viewer_context(
    user_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Viewer context of another member of the active organization, for the
    artifact 'View as' preview. Gated on org membership on both sides: the
    caller must belong to the org (view_members is baseline for members), and
    the target must have a membership here — same fields, same exclusions as
    /users/me/viewer_context."""
    caller_membership = await _get_current_membership(db, current_user, organization)
    if not caller_membership:
        raise HTTPException(status_code=403, detail="Not a member of this organization")
    result = await db.execute(
        select(Membership).where(
            Membership.user_id == user_id,
            Membership.organization_id == organization.id,
            Membership.deleted_at.is_(None),
        )
    )
    membership = result.scalars().first()
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found in this organization")
    target = await db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    return ViewerContextSchema(
        id=str(target.id),
        name=target.name,
        email=target.email,
        image_url=target.image_url,
        role=membership.role,
        profile_attributes=membership.profile_attributes or None,
        groups=await _resolve_viewer_groups(db, str(target.id), str(organization.id)),
    )


class UserDefaultModelSchema(BaseModel):
    # LLMModel.id (not the provider model string). None = follow the org default.
    model_id: Optional[str] = None


@router.get("/users/me/default_model", response_model=UserDefaultModelSchema)
async def get_my_default_model(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the current user's default LLM model preference for the active
    organization (raw preference; resolution/fallback happens at use time)."""
    model_id = await llm_service.get_user_default_model_id(db, organization, current_user)
    return UserDefaultModelSchema(model_id=model_id)


@router.put("/users/me/default_model", response_model=UserDefaultModelSchema)
async def update_my_default_model(
    payload: UserDefaultModelSchema,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Set or clear (model_id=null) the current user's default LLM model.
    Self-service, but the model must be one the user is allowed to use."""
    model_id = await llm_service.set_user_default_model(db, organization, current_user, payload.model_id)
    return UserDefaultModelSchema(model_id=model_id)


class UserCheckinsSchema(BaseModel):
    # True = the agent may follow up with this user on its own (check-ins).
    enabled: bool = True
    # Read-only: whether the org has agent check-ins turned on at all. The
    # personal toggle only matters (and is only shown) while this is true.
    available: bool = False


async def _checkins_available(db: AsyncSession, organization: Organization) -> bool:
    from app.services.checkin_policy import feature_enabled, load_org_settings
    return feature_enabled(await load_org_settings(db, str(organization.id)))


@router.get("/users/me/checkins", response_model=UserCheckinsSchema)
async def get_my_checkins(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """The current user's agent check-in preference in the active org."""
    membership = await _get_current_membership(db, current_user, organization)
    return UserCheckinsSchema(
        enabled=not bool(getattr(membership, "checkins_opt_out", False)),
        available=await _checkins_available(db, organization),
    )


@router.put("/users/me/checkins", response_model=UserCheckinsSchema)
async def update_my_checkins(
    payload: UserCheckinsSchema,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Opt in/out of agent check-ins for yourself. Opting out also cancels
    your pending check-ins in this org right away."""
    membership = await _get_current_membership(db, current_user, organization)
    if membership is None:
        raise HTTPException(status_code=404, detail="Membership not found")
    membership.checkins_opt_out = not payload.enabled
    await db.commit()
    if not payload.enabled:
        from app.models.agent_checkin import AgentCheckin, REASON_OPTED_OUT
        from app.services.checkin_service import checkin_service
        await checkin_service._cancel_where(
            db, REASON_OPTED_OUT,
            AgentCheckin.organization_id == str(organization.id),
            AgentCheckin.user_id == str(current_user.id),
        )
    return UserCheckinsSchema(
        enabled=payload.enabled,
        available=await _checkins_available(db, organization),
    )


class UserDefaultAgentsSchema(BaseModel):
    # data_source ids the user pinned in the prompt box. An EMPTY list is not
    # "no agents" — it is Auto, the absence of a pin, which the backend
    # resolves per run against the user's access (see
    # agent_focus_common.report_selection_is_auto). Listing every agent here
    # would instead freeze today's roster.
    data_source_ids: list[str] = Field(default_factory=list)
    agent_folder_ids: list[str] = Field(default_factory=list)


async def _pinnable_folders(db, user, org, ids):
    if not ids:
        return []
    from app.models.folder import Folder
    from app.core.permission_resolver import resolve_permissions
    rights = await resolve_permissions(db, user.id, org.id)
    live = set(await db.scalars(select(Folder.id).where(
        Folder.organization_id == org.id, Folder.deleted_at.is_(None), Folder.id.in_(ids))))
    return [fid for fid in dict.fromkeys(ids)
            if fid in live and rights.has_resource_permission("folder", fid, "view")]


@router.get("/users/me/default_agents", response_model=UserDefaultAgentsSchema)
async def get_my_default_agents(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Return the current user's default agent scope for the active
    organization, pruned to the agents they can still pin. A scope whose
    agents have all gone away comes back empty — that is Auto, and it is the
    right answer: it never leaves the picker naming an agent that isn't
    there."""
    membership = await _get_current_membership(db, current_user, organization)
    stored = (membership.default_data_source_ids if membership else None) or []
    ids = await data_source_service.filter_pinnable_data_source_ids(
        db, stored, current_user, organization
    )
    folders = await _pinnable_folders(db, current_user, organization, membership.default_agent_folder_ids if membership else [])
    return UserDefaultAgentsSchema(data_source_ids=ids, agent_folder_ids=folders)


@router.put("/users/me/default_agents", response_model=UserDefaultAgentsSchema)
async def update_my_default_agents(
    payload: UserDefaultAgentsSchema,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Set or clear (empty list = Auto) the current user's default agent
    scope. Self-service: any member may pin their own scope, but only to
    agents they can actually see — ids they can't are dropped rather than
    rejected, so a stale tab racing an agent deletion still saves the rest.
    The response is what was stored, so the client can reconcile."""
    membership = await _get_current_membership(db, current_user, organization)
    if not membership:
        raise HTTPException(status_code=404, detail="Membership not found")

    ids = await data_source_service.filter_pinnable_data_source_ids(
        db, payload.data_source_ids, current_user, organization
    )
    # Store [] rather than NULL for a deliberate Auto: both read as Auto, and
    # keeping the row distinguishable helps when debugging a user's scope.
    membership.default_data_source_ids = ids
    folders = await _pinnable_folders(db, current_user, organization, payload.agent_folder_ids)
    membership.default_agent_folder_ids = folders
    await db.commit()
    return UserDefaultAgentsSchema(data_source_ids=ids, agent_folder_ids=folders)


_AVATAR_MAX_BYTES = 5 * 1024 * 1024  # 5 MB upload cap


_AVATAR_URL_PREFIX = "/api/users/avatar/"


def _avatar_dir() -> str:
    return os.path.realpath(os.path.join(os.getcwd(), "uploads", "avatars"))


async def _stored_avatar_url(db: AsyncSession, user_id) -> Optional[str]:
    # current_user lives on the auth session and may be stale; read the row.
    return (await db.execute(
        select(User.image_url).where(User.id == str(user_id))
    )).scalar_one_or_none()


def _remove_avatar_file(image_url: Optional[str], user_id) -> None:
    """Delete the stored file behind one of this user's avatar URLs.

    Avatars are served publicly by key, so a file left on disk stays
    reachable at its old URL after the user removed or replaced it. Only a
    file this route wrote for this user (``{user_id}-<digest>.png`` in the
    avatars dir) is touched; anything else — an external URL, another
    user's key, a path escape — is ignored.
    """
    if not image_url or not image_url.startswith(_AVATAR_URL_PREFIX):
        return
    key = image_url[len(_AVATAR_URL_PREFIX):]
    if "/" in key or "\\" in key or ".." in key or not key.startswith(f"{user_id}-"):
        return
    base_dir = _avatar_dir()
    path = os.path.realpath(os.path.join(base_dir, key))
    if not path.startswith(base_dir + os.sep):
        return
    try:
        os.remove(path)
    except OSError:
        pass
    from app.services import storage
    storage.discard(path)


class UserAvatarSchema(BaseModel):
    image_url: Optional[str] = None


@router.post("/users/me/avatar", response_model=UserAvatarSchema)
async def upload_my_avatar(
    avatar: UploadFile = File(...),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Upload the current user's profile image. The image is normalized to a
    square 256x256 PNG and served publicly via /api/users/avatar/{key}."""
    raw = await avatar.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(raw) > _AVATAR_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image is too large (max 5 MB)")

    try:
        image = Image.open(BytesIO(raw))
        image.load()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")

    image = image.convert("RGBA")

    # Center-crop to a square, then resize to 256x256 for a consistent avatar.
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    image = image.crop((left, top, left + side, top + side))
    image = image.resize((256, 256), Image.Resampling.LANCZOS)

    base_dir = os.path.abspath(os.path.join(os.getcwd(), "uploads", "avatars"))
    os.makedirs(base_dir, exist_ok=True)

    digest = hashlib.sha256(raw).hexdigest()[:16]
    filename = f"{current_user.id}-{digest}.png"
    file_path = os.path.join(base_dir, filename)

    buf = BytesIO()
    image.save(buf, format="PNG")
    with open(file_path, "wb") as f:
        f.write(buf.getvalue())
    from app.services import storage
    try:
        await storage.apersist(file_path, "image/png")
    except storage.StorageError:
        raise HTTPException(status_code=503, detail="File storage is unavailable; the image was not saved.")

    image_url = f"/api/users/avatar/{filename}"
    previous_url = await _stored_avatar_url(db, current_user.id)
    # current_user is bound to the auth/user-manager session, not `db`, so we
    # update via a statement rather than mutating the ORM object (mirrors
    # _update_last_seen in app/core/auth.py).
    await db.execute(
        update(User).where(User.id == str(current_user.id)).values(image_url=image_url)
    )
    await db.commit()
    # Re-uploading the same image yields the same key; keep that file.
    if previous_url != image_url:
        _remove_avatar_file(previous_url, current_user.id)
    return UserAvatarSchema(image_url=image_url)


@router.delete("/users/me/avatar", response_model=UserAvatarSchema)
async def delete_my_avatar(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Remove the current user's avatar, reverting to the initial placeholder."""
    previous_url = await _stored_avatar_url(db, current_user.id)
    await db.execute(
        update(User).where(User.id == str(current_user.id)).values(image_url=None)
    )
    await db.commit()
    _remove_avatar_file(previous_url, current_user.id)
    return UserAvatarSchema(image_url=None)
