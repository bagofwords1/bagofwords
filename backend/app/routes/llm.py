from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Optional
from pydantic import BaseModel, Field

from app.ee.audit.service import audit_service
from app.dependencies import get_async_db, get_current_organization
from app.models.user import User
from app.models.organization import Organization
from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.ee.license import require_enterprise
from app.errors import AppError
from app.services.llm_service import LLMService
from app.schemas.llm_schema import (
    LLMProviderSchema,
    LLMProviderCreate,
    LLMProviderUpdate,
    LLMProviderTestConnection,
    ModelReasoningUpdate,
    ModelReasoningTest,
    LLMModelSchema,
    LLMModelCreate,
    LLMModelUpdate,
    LLMModelSchemaWithProvider,
    LiteLLMAutoSyncSettings,
    LiteLLMDiscoverRequest,
    LiteLLMDiscoverResponse,
    LiteLLMSyncRequest,
    LiteLLMSyncResponse,
)
from app.services.litellm_sync_service import litellm_sync_service
from app.settings.logging_config import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["llm"])
llm_service = LLMService()

@router.get("/llm/available_providers", response_model=list[dict])
@requires_permission('manage_llm', resource_scoped=True)
async def get_available_providers(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await llm_service.get_available_providers(db, organization, current_user)

@router.get("/llm/available_models", response_model=list[dict])
@requires_permission('manage_llm', resource_scoped=True)
async def get_available_models(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await llm_service.get_available_models(db, organization, current_user)

@router.post("/llm/test_connection", response_model=dict)
@requires_permission('manage_llm', resource_scoped=True)
async def test_connection(
    provider: LLMProviderTestConnection,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    as_manager = False
    if provider.provider_id:
        as_manager = await _require_provider_manage(db, current_user, organization, provider.provider_id, "llm_provider.test_connection")
    else:
        await _require_llm_admin(db, current_user, organization, "llm_provider.test_connection")
    try:
        return await llm_service.test_connection(db, organization, current_user, provider, as_manager=as_manager)
    except (HTTPException, AppError):
        # Typed refusals (e.g. a provider manager testing the host's cloud
        # identity on a new endpoint) must stay errors, not "connection failed".
        raise
    except Exception as e:
        logger.error("LLM test_connection route error: %s", e, exc_info=True)
        return {"success": False, "message": str(e)}

# ── Who may manage what ─────────────────────────────────────────────────
#
# Org-wide ``manage_llm`` covers everything. A provider manager (a member an
# LLM admin named on one provider, see LLMService.add_provider_manager) may
# manage that provider and its models only. Routes that a provider manager may
# use declare ``@requires_permission('manage_llm', resource_scoped=True)`` — a
# provider grant implies ``manage_llm`` on that provider, which gets them past
# the door — and then name the specific provider with one of these checks.

async def _llm_provider_scope(db: AsyncSession, user: User, organization: Organization):
    """(is_llm_admin, ids of the live providers the user manages)."""
    from app.core.permission_resolver import resolve_permissions
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    if resolved.has_org_permission("manage_llm"):
        return True, set()
    return False, await llm_service.managed_provider_ids(db, organization, user)


async def _deny_llm(db, user, organization, action: str, resource_type: str = None, resource_id: str = None):
    try:
        await audit_service.log(
            db=db, organization_id=str(organization.id), action=f"{action}.denied",
            user_id=str(user.id), resource_type=resource_type, resource_id=resource_id,
            details={"reason": "not_llm_admin_or_provider_manager"},
        )
    except Exception:
        pass
    raise HTTPException(status_code=403, detail="You need to manage LLM settings or this provider.")


async def _require_llm_admin(db, user, organization, action: str) -> None:
    is_admin, _ = await _llm_provider_scope(db, user, organization)
    if not is_admin:
        await _deny_llm(db, user, organization, action)


async def _require_provider_manage(db, user, organization, provider_id: str, action: str) -> bool:
    """Authorize an action on one provider; True when the caller acts as its
    manager rather than as an org LLM admin."""
    is_admin, managed = await _llm_provider_scope(db, user, organization)
    if is_admin:
        return False
    if str(provider_id) in managed:
        return True
    await _deny_llm(db, user, organization, action, "llm_provider", str(provider_id))


async def _require_model_manage(db, user, organization, model_id: str, action: str) -> bool:
    """Authorize an action on one model by way of its provider."""
    from sqlalchemy import select
    from app.models.llm_model import LLMModel
    is_admin, managed = await _llm_provider_scope(db, user, organization)
    if is_admin:
        return False
    provider_id = (await db.execute(
        select(LLMModel.provider_id).where(
            LLMModel.id == str(model_id), LLMModel.organization_id == str(organization.id),
            LLMModel.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if provider_id is not None and str(provider_id) in managed:
        return True
    await _deny_llm(db, user, organization, action, "llm_model", str(model_id))


# Listing and removing managers stay open without the license, so an admin can
# always see and revoke a grant (which confers nothing while the feature is off).
@router.get("/llm/providers/{provider_id}/managers")
@requires_permission('manage_llm')
async def list_provider_managers(
    provider_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Members who manage this provider (its credentials, models and their
    settings, routing hints)."""
    return await llm_service.list_provider_managers(db, organization, provider_id)


@router.put("/llm/providers/{provider_id}/managers/{user_id}")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def add_provider_manager(
    provider_id: str,
    user_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Let an org member manage this provider. Org LLM admins only."""
    return await llm_service.add_provider_manager(db, organization, current_user, provider_id, user_id)


@router.delete("/llm/providers/{provider_id}/managers/{user_id}")
@requires_permission('manage_llm')
async def remove_provider_manager(
    provider_id: str,
    user_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Stop a member from managing this provider. Org LLM admins only."""
    return await llm_service.remove_provider_manager(db, organization, current_user, provider_id, user_id)


@router.get("/llm/providers", response_model=List[LLMProviderSchema])
@requires_permission('manage_llm', resource_scoped=True)
async def get_providers(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Get all LLM providers for the organization (a provider manager: the
    providers they manage)."""
    is_admin, managed = await _llm_provider_scope(db, current_user, organization)
    providers = await llm_service.get_providers(db, organization, current_user)
    if is_admin:
        return providers
    return [p for p in providers if str(p.id) in managed]

@router.post("/llm/providers", response_model=LLMProviderSchema)
@requires_permission('manage_llm')
async def create_provider(
    provider: LLMProviderCreate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Create a new custom LLM provider"""
    return await llm_service.create_provider(db, organization, current_user, provider)


@router.put("/llm/providers/{provider_id}", response_model=LLMProviderSchema)
@requires_permission('manage_llm', resource_scoped=True)
async def update_provider(
    provider_id: str,
    provider: LLMProviderUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Update provider settings"""
    as_manager = await _require_provider_manage(db, current_user, organization, provider_id, "llm_provider.updated")
    return await llm_service.update_provider(db, organization, current_user, provider_id, provider, as_manager=as_manager)

@router.post("/llm/litellm/discover", response_model=LiteLLMDiscoverResponse)
@requires_permission('manage_llm')
async def discover_litellm_models(
    body: LiteLLMDiscoverRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """List the chat models a LiteLLM proxy serves. Saves nothing. Org LLM admins only."""
    return await litellm_sync_service.discover(db, organization, current_user, body)


@router.post("/llm/providers/{provider_id}/litellm/sync", response_model=LiteLLMSyncResponse)
@requires_permission('manage_llm')
async def sync_litellm_models(
    provider_id: str,
    body: LiteLLMSyncRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Re-read a LiteLLM provider's proxy: refresh its models' facts, add the
    named models, remove the named models that left the proxy. Org LLM admins only."""
    return await litellm_sync_service.sync(db, organization, current_user, provider_id, body)


@router.put("/llm/providers/{provider_id}/litellm/auto_sync", response_model=LLMProviderSchema)
@requires_permission('manage_llm')
async def set_litellm_auto_sync(
    provider_id: str,
    body: LiteLLMAutoSyncSettings,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Switch a LiteLLM provider's automatic sync, and whether it adds new
    models and removes models that left the proxy. Org LLM admins only."""
    return await litellm_sync_service.set_auto_sync(db, organization, current_user, provider_id, body)


@router.delete("/llm/providers/{provider_id}")
@requires_permission('manage_llm')
async def delete_provider(
    provider_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Delete a custom provider (preset providers cannot be deleted)"""
    return await llm_service.delete_provider(db, organization, current_user, provider_id)

@router.get("/llm/models", response_model=List[LLMModelSchemaWithProvider])
async def get_models(
    is_enabled: bool = None,
    kind: str = "chat",
    manage: bool = False,
    include: str | None = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Get all LLM models, optionally filtered by status.

    Every member needs the model list (model picker, chat), but the nested
    provider's ``additional_config`` (custom header values, endpoints) and
    ``credentials`` are admin-only: they are returned only to callers holding
    ``manage_llm``, the permission that gates the rest of the LLM admin API,
    and to a provider's managers for that provider.

    ``manage=true`` is the settings-table listing: every model (restricted
    ones included) for an LLM admin, the managed providers' models for a
    provider manager, 403 for anyone else.
    """
    if kind not in ("chat", "decision", "all"):
        raise HTTPException(status_code=400, detail="kind must be 'chat', 'decision' or 'all'")
    is_admin, managed = await _llm_provider_scope(db, current_user, organization)
    scope = None
    if manage:
        # The settings table: every model for an LLM admin, the managed
        # providers' models for a provider manager, nothing for anyone else.
        if not is_admin and not managed:
            await _deny_llm(db, current_user, organization, "llm_model.list_manage")
        scope = "all" if is_admin else managed
    models = await llm_service.get_models(db, organization, current_user, is_enabled, kind=kind, manage_scope=scope, include=include)
    out = [LLMModelSchemaWithProvider.model_validate(m) for m in models]
    if not is_admin:
        for m in out:
            if str(m.provider.id) not in managed:
                m.provider.additional_config = None
                m.provider.credentials = None
    return out

@router.post("/llm/models", response_model=LLMModelSchema)
@requires_permission('manage_llm')
async def create_model(
    model: LLMModelCreate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Create a new custom model"""
    created = await llm_service.create_model(db, organization, current_user, model)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="llm_model.created",
            user_id=current_user.id, resource_type="llm_model",
            resource_id=str(getattr(created, "id", "") or ""),
            details={"name": getattr(model, "model_id", None) or getattr(model, "name", None)},
            request=request,
        )
    except Exception:
        pass
    return created

@router.get("/llm/voice")
async def get_voice_transcription(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Which transcription model turns voice messages into text.

    ``setting`` is the stored choice (a model id, "off", or null for
    automatic), ``effective_model_id`` the model in use right now, and
    ``models`` the enabled transcription models in the order the automatic
    choice prefers them. Names only: open to every member, like the model list.
    """
    return await llm_service.voice_transcription_status(db, organization)


class TranscriptionTestRequest(BaseModel):
    provider_id: str
    model_id: str = Field(min_length=1, max_length=200)


@router.post("/llm/transcription/test")
@requires_permission('manage_llm')
async def test_transcription_model(
    body: TranscriptionTestRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Transcribe a short built-in recording with a model id on one of the
    organization's providers, before it is saved: ``{success, transcript,
    message}``."""
    return await llm_service.test_transcription_model(db, organization, body.provider_id, body.model_id.strip())


# response_model matters here: without it FastAPI serializes the raw ORM row,
# and LLMModel.provider -> LLMProvider.models -> LLMModel cycles until it hits
# RecursionError. Nothing called this endpoint until the rename UI landed, so
# the crash sat undiscovered — POST above always had the schema.
@router.patch("/llm/models/{model_id}", response_model=LLMModelSchema)
@requires_permission('manage_llm', resource_scoped=True)
async def update_model(
    model_id: str,
    model: LLMModelUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Update model settings"""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.updated")
    updated = await llm_service.update_model(db, organization, current_user, model_id, model)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="llm_model.updated",
            user_id=current_user.id, resource_type="llm_model", resource_id=str(model_id),
            details={"fields": list(model.dict(exclude_unset=True).keys())},
            request=request,
        )
    except Exception:
        pass
    return updated

@router.delete("/llm/models/{model_id}")
@requires_permission('manage_llm')
async def delete_model(
    model_id: str,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Delete a custom model (preset models cannot be deleted)"""
    result = await llm_service.delete_model(db, organization, current_user, model_id)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="llm_model.deleted",
            user_id=current_user.id, resource_type="llm_model", resource_id=str(model_id),
            request=request,
        )
    except Exception:
        pass
    return result

@router.post("/llm/providers/{provider_id}/toggle")
@requires_permission('manage_llm', resource_scoped=True)
async def toggle_provider(
    provider_id: str,
    enabled: bool,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Enable/disable a provider"""
    as_manager = await _require_provider_manage(db, current_user, organization, provider_id, "llm_provider.toggled")
    return await llm_service.toggle_provider(db, organization, current_user, provider_id, enabled, as_manager=as_manager)

@router.post("/llm/models/{model_id}/toggle")
@requires_permission('manage_llm', resource_scoped=True)
async def toggle_model(
    model_id: str,
    enabled: bool,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Enable/disable a model"""
    as_manager = await _require_model_manage(db, current_user, organization, model_id, "llm_model.toggled")
    return await llm_service.toggle_model(db, organization, current_user, model_id, enabled, as_manager=as_manager)

@router.post("/llm/models/{model_id}/toggle_vision")
@requires_permission('manage_llm', resource_scoped=True)
async def toggle_model_vision(
    model_id: str,
    enabled: bool,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Manually enable/disable image (vision) support for a model."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.vision")
    return await llm_service.toggle_vision(db, organization, current_user, model_id, enabled)

@router.post("/llm/models/{model_id}/toggle_image_generation")
@requires_permission('manage_llm', resource_scoped=True)
async def toggle_model_image_generation(
    model_id: str,
    enabled: bool,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Manually mark/unmark a model as an image-generation model."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.image_generation")
    return await llm_service.toggle_image_generation(db, organization, current_user, model_id, enabled)

@router.post("/llm/models/{model_id}/set_temperature")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_temperature(
    model_id: str,
    temperature: float | None = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a model's explicit sampling temperature (0-2). Omit to reset — no temperature is sent and the endpoint's default applies."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.temperature")
    return await llm_service.set_temperature(db, organization, current_user, model_id, temperature)

@router.post("/llm/models/{model_id}/set_max_images")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_max_images(
    model_id: str,
    limit: int | None = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set the most images the model accepts in one request (self-hosted endpoints). Omit to remove the limit."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.max_images")
    return await llm_service.set_max_images(db, organization, current_user, model_id, limit)

@router.post("/llm/models/{model_id}/set_context_profile")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_context_profile(
    model_id: str,
    profile: str = "auto",
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set how much fixed prompt this model is sent: auto (the organization's
    setting), slim, compact or regular. See app/ai/context_profiles.py."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.context_profile")
    return await llm_service.set_context_profile(db, organization, current_user, model_id, profile)

@router.get("/llm/models/{model_id}/context_profile")
@requires_permission('manage_llm', resource_scoped=True)
async def get_model_context_profile(
    model_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The model's setting and the profile it resolves to (and why)."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.context_profile")
    return await llm_service.get_context_profile(db, organization, model_id)

@router.post("/llm/models/{model_id}/set_context_window")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_context_window(
    model_id: str,
    tokens: int | None = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Manually size a model's context window (tokens). Omit tokens to reset to the catalog default."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.context_window")
    return await llm_service.set_context_window(db, organization, current_user, model_id, tokens)

@router.post("/llm/models/{model_id}/set_default")
@requires_permission('manage_llm')
async def set_default_model(
    model_id: str,
    small: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a model as the default model for the organization. Use small=true for small default."""
    return await llm_service.set_default_model(db, current_user, organization, model_id, small=small)


class PricingUpdate(BaseModel):
    input_cost_per_million_tokens_usd: Optional[float] = None
    output_cost_per_million_tokens_usd: Optional[float] = None


@router.post("/llm/models/{model_id}/pricing")
@requires_permission('manage_llm')
async def set_model_pricing(
    model_id: str,
    body: PricingUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a model's per-million-token USD pricing (input/output). An omitted
    field is left unchanged; a field sent explicitly as null clears the admin
    override and reverts to the catalog price."""
    fields_set = body.model_fields_set
    return await llm_service.set_pricing(
        db, organization, current_user, model_id,
        body.input_cost_per_million_tokens_usd,
        body.output_cost_per_million_tokens_usd,
        input_set="input_cost_per_million_tokens_usd" in fields_set,
        output_set="output_cost_per_million_tokens_usd" in fields_set,
    )


@router.post("/llm/models/{model_id}/reasoning")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_reasoning(
    model_id: str,
    body: ModelReasoningUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a model's reasoning settings: mode (auto / behaves like / generic /
    custom / off), its default level, and raw request fields per level."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.reasoning")
    return await llm_service.set_reasoning(db, organization, current_user, model_id, body)


@router.post("/llm/models/{model_id}/test_reasoning")
@requires_permission('manage_llm', resource_scoped=True)
async def test_model_reasoning(
    model_id: str,
    body: ModelReasoningTest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Send one tool-calling request at the given level with the model's saved
    reasoning settings, and report what it ran as and what came back."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.test_reasoning")
    return await llm_service.test_reasoning(db, organization, current_user, model_id, body.effort)


class RoutingHintUpdate(BaseModel):
    hint: Optional[str] = None


@router.post("/llm/models/{model_id}/routing_hint")
@require_enterprise(feature="model_routing")
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_routing_hint(
    model_id: str,
    body: RoutingHintUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set/clear a model's Auto-router guidance (stored on config.routing_hint).
    A non-empty hint makes the model a routing target; empty clears it."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.routing_hint")
    return await llm_service.set_routing_hint(db, organization, current_user, model_id, body.hint)


# ── Decision models ──────────────────────────────────────────────────────

class DecisionSettingsUpdate(BaseModel):
    """Only the keys sent change; null resets a key to the catalog default.
    Validated in app.ai.llm.decisions.validate_settings."""
    decision_format: Optional[str] = None
    decision_path: Optional[str] = None
    api_model_id: Optional[str] = None
    max_questions: Optional[int] = None
    question_types: Optional[List[str]] = None
    timeout_ms: Optional[int] = None
    keep_alive: Optional[str] = None
    prompt_caching: Optional[bool] = None
    max_concurrency: Optional[int] = None
    max_rps: Optional[float] = None


@router.put("/llm/models/{model_id}/decision", response_model=LLMModelSchema)
@requires_permission('manage_llm', resource_scoped=True)
async def set_model_decision_settings(
    model_id: str,
    body: DecisionSettingsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a decision model's wire settings (format, path, wire model id,
    question limits, timeout, keep_alive, prompt caching)."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.decision")
    update = body.model_dump(exclude_unset=True)
    return await llm_service.update_decision_settings(db, organization, current_user, model_id, update)


@router.post("/llm/models/{model_id}/test_decision")
@requires_permission('manage_llm', resource_scoped=True)
async def test_model_decision(
    model_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Ask the decision model one yes/no question; returns its probability and latency."""
    await _require_model_manage(db, current_user, organization, model_id, "llm_model.test_decision")
    return await llm_service.test_decision(db, organization, current_user, model_id)


# ── LLM fallback order (Enterprise) ──────────────────────────────────────

class FallbackOrderUpdate(BaseModel):
    model_ids: list[str]


@router.get("/llm/fallback_order")
@requires_permission('manage_llm')
async def get_llm_fallback_order(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Current fallback state: toggle + ordered model list. Read is not
    license-gated so the UI can show the (locked) state in community mode."""
    return await llm_service.get_fallback_order(db, organization, current_user)


@router.post("/llm/fallback_order")
@require_enterprise(feature="llm_fallback")
@requires_permission('manage_llm')
async def set_llm_fallback_order(
    body: FallbackOrderUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Replace the org's ordered LLM fallback list (tried top-to-bottom when
    the active model fails with a rate limit / overload / network error)."""
    return await llm_service.set_fallback_order(db, organization, current_user, body.model_ids)


# ── Per-model access control (Enterprise) ────────────────────────────────

class ModelAccessAdd(BaseModel):
    principal_type: str  # "user" | "group" | "role"
    principal_id: str = Field(min_length=1, max_length=36)  # user/group/role id (String(36) column)


class ModelRestrictionUpdate(BaseModel):
    is_restricted: bool


@router.get("/llm/model-access/by-principal")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def list_models_for_principal(
    principal_type: str,
    principal_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """List restricted models with whether a principal (role/group/user) can use each."""
    return await llm_service.list_models_for_principal(
        db, organization, current_user, principal_type, principal_id
    )


@router.get("/llm/models/{model_id}/access")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def get_model_access(
    model_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Get the restriction state and granted principals for a model."""
    return await llm_service.get_model_access(db, organization, current_user, model_id)


@router.put("/llm/models/{model_id}/restricted")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def set_model_restricted(
    model_id: str,
    payload: ModelRestrictionUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Mark a model as access-restricted (or open it back up)."""
    return await llm_service.set_model_restricted(db, organization, current_user, model_id, payload.is_restricted)


@router.post("/llm/models/{model_id}/access")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def add_model_access(
    model_id: str,
    payload: ModelAccessAdd,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Grant a user/group/role access to a restricted model."""
    return await llm_service.add_model_access(
        db, organization, current_user, model_id, payload.principal_type, payload.principal_id
    )


@router.delete("/llm/models/{model_id}/access/{grant_id}")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def remove_model_access(
    model_id: str,
    grant_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Revoke a model access grant."""
    return await llm_service.remove_model_access(db, organization, current_user, model_id, grant_id)


# ── Group-level default models (EE llm_access_control) ──────────────────────

class GroupLLMDefaultsUpdate(BaseModel):
    default_llm_model_id: Optional[str] = None
    small_default_llm_model_id: Optional[str] = None
    default_llm_priority: Optional[int] = None


async def _group_llm_scope(db: AsyncSession, user: User, organization: Organization):
    """(is_llm_admin, ids of the groups the user manages).

    An org LLM admin (``manage_llm``) acts on every group. A group manager
    (see docs/feedback-loops/group-manager.md) acts on the groups they manage
    only, and only on those groups' default / small default model.
    """
    from app.core.permission_resolver import resolve_permissions, GROUP_MANAGER_PERMISSION
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    managed = {
        rid for (rtype, rid), perms in resolved.resource_permissions.items()
        if rtype == "group" and GROUP_MANAGER_PERMISSION in perms
    }
    return resolved.has_org_permission("manage_llm"), managed


async def _deny_group_llm(db, user, organization, action: str, group_id: Optional[str] = None):
    try:
        await audit_service.log(
            db=db, organization_id=str(organization.id), action=f"{action}.denied",
            user_id=str(user.id), resource_type="group", resource_id=group_id,
            details={"reason": "not_llm_admin_or_group_manager"},
        )
    except Exception:
        pass
    raise HTTPException(status_code=403, detail="You need to manage LLM settings or this group.")


@router.get("/llm/group-defaults")
@require_enterprise(feature="llm_access_control")
@requires_permission('view_members')
async def list_group_llm_defaults(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Groups with their default / small default model and priority: every
    group for an LLM admin, the groups they manage for a group manager."""
    is_admin, managed = await _group_llm_scope(db, current_user, organization)
    if is_admin:
        return await llm_service.list_group_defaults(db, organization, current_user)
    if managed:
        return await llm_service.list_group_defaults(db, organization, current_user, group_ids=managed)
    await _deny_group_llm(db, current_user, organization, "group.llm_defaults_list")


@router.get("/llm/group-defaults/{group_id}/choices")
@require_enterprise(feature="llm_access_control")
@requires_permission('view_members')
async def list_group_llm_default_choices(
    group_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Models that may be picked as this group's default. For a group manager
    these are only the models the group can already use (open to everyone, or
    granted to the group or one of its roles)."""
    is_admin, managed = await _group_llm_scope(db, current_user, organization)
    if not is_admin and str(group_id) not in managed:
        await _deny_group_llm(db, current_user, organization, "group.llm_defaults_choices", group_id)
    return await llm_service.group_default_choices(db, organization, group_id, as_manager=not is_admin)


@router.put("/llm/group-defaults/{group_id}")
@require_enterprise(feature="llm_access_control")
@requires_permission('view_members')
async def set_group_llm_defaults(
    group_id: str,
    payload: GroupLLMDefaultsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Set a group's default models. Only the fields sent are changed; send a
    model id as null to clear it (the group then inherits the org default).
    A group's default is usable by its members even when restricted.

    LLM admins may change any group and its priority. A manager of the group
    may change its default / small default only, to models the group can
    already use."""
    is_admin, managed = await _group_llm_scope(db, current_user, organization)
    if not is_admin and str(group_id) not in managed:
        await _deny_group_llm(db, current_user, organization, "group.llm_defaults_changed", group_id)
    return await llm_service.set_group_defaults(
        db, organization, current_user, group_id, payload.model_dump(exclude_unset=True),
        as_manager=not is_admin,
    )


@router.get("/llm/default-coverage")
@require_enterprise(feature="llm_access_control")
@requires_permission('manage_llm')
async def get_llm_default_coverage(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Members who inherit no group or org default (e.g. the org default is
    restricted and none of their groups has a default)."""
    return await llm_service.get_default_coverage(db, organization, current_user)
