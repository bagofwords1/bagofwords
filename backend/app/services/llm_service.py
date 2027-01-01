from sqlalchemy import and_, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.models.llm_provider import LLMProvider
from app.models.llm_model import LLMModel
from app.models.organization import Organization
from app.models.user import User
from app.settings.config import settings
from app.models.llm_provider import LLM_PROVIDER_DETAILS, EDITABLE_MODEL_ID_PROVIDER_TYPES
from app.models.llm_model import (
    LLM_MODEL_DETAILS, DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW, GENERAL_CHAT_EXCLUDED_KINDS,
    NON_CHAT_MODEL_KINDS, TRANSCRIPTION_KIND,
)
from app.schemas.llm_schema import LLMModelSchema, LLMProviderTestConnection
from app.ai.llm.llm import LLM
from app.utils.llm_provider_types import LITELLM_PROVIDER_TYPE, is_openai_compatible
from app.ai.llm.header_injection import validate_header_config
from app.dependencies import async_session_maker
from datetime import datetime
from typing import Optional, TYPE_CHECKING
import json
from app.core.telemetry import telemetry
from app.core.url_safety import UnsafeURLError, check_admin_url
from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.settings.logging_config import get_logger

if TYPE_CHECKING:  # names used only in annotations
    from app.schemas.llm_schema import ModelReasoningUpdate

logger = get_logger(__name__)

# additional_config keys that decide which host a provider's credentials are
# sent to (and whether TLS is verified). Changing any of these in a test must
# not reuse stored secrets. Value is the default when the key is absent.
_DESTINATION_CONFIG_KEYS = {"base_url": None, "endpoint_url": None, "verify_ssl": True}

# additional_config keys that decide which identity a provider's stored secrets
# act as, per provider type. The secrets still go to the same host, so an
# admin may change these freely; a provider manager who does must enter the
# secrets again, or the org's keys would act as a role the manager chose.
_MANAGER_REBIND_CONFIG_KEYS = {"bedrock": {"role_arn": None, "external_id": None}}


def _config_moved(before_cfg: dict, after_cfg: dict, keys: dict) -> bool:
    before_cfg, after_cfg = before_cfg or {}, after_cfg or {}
    return any(before_cfg.get(k, d) != after_cfg.get(k, d) for k, d in keys.items())

# Auth modes that authenticate with the server's own cloud identity (no stored
# secret): (modes, default mode, settings that decide where/what that identity
# is used for). A provider manager may not move these or switch into them —
# that would hand the host's identity to a destination or scope no org admin
# approved. See LLMService._host_identity_change.
_HOST_IDENTITY_MODES = {
    "azure": ({"entra_default"}, "api_key", ("endpoint_url", "verify_ssl")),
    # The role is part of the scope: assuming another role with the host's
    # identity reaches whatever that role can.
    "bedrock": ({"iam"}, "iam", ("region", "role_arn", "external_id")),
    "vertex": ({"adc"}, "adc", ("project_id", "location")),
}


def _host_identity_change(provider_type: str, before_cfg: dict, after_cfg: dict) -> bool:
    """True when ``after_cfg`` uses the host's cloud identity on settings an
    admin didn't save: either it switches into a host-identity mode, or it
    changes the destination/scope while in one."""
    spec = _HOST_IDENTITY_MODES.get(provider_type)
    if spec is None:
        return False
    modes, default_mode, scope_keys = spec
    before_cfg, after_cfg = before_cfg or {}, after_cfg or {}
    if (after_cfg.get("auth_mode") or default_mode) not in modes:
        return False
    if (before_cfg.get("auth_mode") or default_mode) not in modes:
        return True
    keys = set(scope_keys) | set(_DESTINATION_CONFIG_KEYS)
    return any(before_cfg.get(k, _DESTINATION_CONFIG_KEYS.get(k)) != after_cfg.get(k, _DESTINATION_CONFIG_KEYS.get(k))
               for k in keys)


def _without_proxy_facts(config):
    """``config["litellm"]`` holds what a LiteLLM proxy reported; only discovery writes it."""
    if isinstance(config, dict) and "litellm" in config:
        return {k: v for k, v in config.items() if k != "litellm"}
    return config


def _check_provider_url(url: str) -> None:
    try:
        check_admin_url(url)
    except UnsafeURLError as e:
        raise HTTPException(status_code=400, detail=str(e))


# Upper bound for a manual context-window override (INTEGER column is 32-bit).
MAX_CONTEXT_WINDOW_TOKENS = 2_147_483_647


def _reject_image_model(model) -> None:
    """Image-generation models produce images; they cannot run a chat. Raised
    wherever a model is picked for chat (explicit pick, personal default,
    report/dashboard model, fallback target)."""
    if getattr(model, "model_kind", "chat") == "agent":
        raise HTTPException(403, detail="Agent models are selected through the assigned agent")
    if getattr(model, "supports_image_generation", False):
        raise HTTPException(
            status_code=400,
            detail="Image-generation models cannot be used for chat. Choose a chat model.",
        )
    if getattr(model, "model_kind", "chat") == TRANSCRIPTION_KIND:
        raise HTTPException(
            status_code=400,
            detail="Transcription models cannot be used for chat. Choose a chat model.",
        )


async def _allow_agent_model(db, organization, user, model, agents) -> bool:
    """A trained agent model is routed to, not picked. The one exception is a
    chat opened to test it (scope.may_test); ``agents`` are that chat's agents."""
    if getattr(model, "model_kind", "chat") != "agent" or agents is None:
        return False
    from app.services.model_training import scope
    return await scope.may_test(db, organization, user, model, agents)


def _reject_decision_model(model, what: str) -> None:
    """Decision models have no chat settings (temperature, reasoning, routing
    guidance) and can never stand in for a chat model."""
    if getattr(model, "model_kind", "chat") == "decision":
        raise HTTPException(status_code=400, detail=f"Decision models do not take {what}.")


def _catalog_model(provider_type: str, model_id: str) -> dict | None:
    return next((m for m in LLM_MODEL_DETAILS
                 if m["model_id"] == model_id and m["provider_type"] == provider_type), None)


def _resolve_model_kind(provider_type: str, model) -> str:
    """What a model being tested or saved is for. ``model`` is a dict or a
    schema object.

    The catalog knows what its own models are, so a client need not say. Then
    what the client did say. A provider that serves decision models only makes
    a model nobody labelled a decision model; one labelled chat is left as it
    is, for _prepare_decision_model to refuse."""
    from app.ai.llm.decisions import DECISION_ONLY_PROVIDER_TYPES
    if isinstance(model, dict):
        model_id, stated = model.get("model_id"), model.get("model_kind")
    else:
        # A schema fills in "chat" for a field that was never sent.
        model_id = model.model_id
        stated = model.model_kind if "model_kind" in model.model_fields_set else None
    known = (_catalog_model(provider_type, model_id) or {}).get("model_kind")
    if known:
        return known
    return stated or ("decision" if provider_type in DECISION_ONLY_PROVIDER_TYPES else "chat")


def _prepare_model_kind(provider_type: str, model) -> str:
    """Settle a model's kind before it is tested or saved, and return it."""
    kind = _resolve_model_kind(provider_type, model)
    if isinstance(model, dict):
        model["model_kind"] = kind
    else:
        model.model_kind = kind
    _prepare_decision_model(provider_type, model)
    return kind


def _prepare_decision_model(provider_type: str, model) -> None:
    """Validate a decision model about to be created on ``provider_type`` and
    normalize its config. ``model`` is a dict or a schema object, its kind
    already settled (_prepare_model_kind)."""
    from app.ai.llm.decisions import (
        DECISION_ONLY_PROVIDER_TYPES, DECISION_PROVIDER_TYPES, FOUNDRY_DECISION_PATH,
        is_foundry_decision_1, validate_settings,
    )
    get = (lambda k, d=None: model.get(k, d)) if isinstance(model, dict) else (lambda k, d=None: getattr(model, k, d))
    if (get("model_kind") or "chat") != "decision":
        if provider_type in DECISION_ONLY_PROVIDER_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"'{provider_type}' serves decision models only; add a chat model to another provider.",
            )
        return
    if provider_type not in DECISION_PROVIDER_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Provider type '{provider_type}' has no decision API; use OpenAI, Azure or an OpenAI-compatible/System One endpoint.",
        )
    cfg = dict(get("config") or {})
    # No sampling settings exist on decision APIs; drop chat-only keys.
    for chat_key in ("temperature", "routing_hint", "reasoning_mode", "reasoning_effort", "reasoning_params", "reasoning_model_id"):
        cfg.pop(chat_key, None)
    decision_cfg = {k: v for k, v in cfg.items() if k in ("decision_format", "decision_path", "api_model_id",
                                                          "max_questions", "question_types", "timeout_ms",
                                                          "keep_alive", "prompt_caching",
                                                          "max_concurrency", "max_rps")}
    try:
        validate_settings(decision_cfg)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if is_foundry_decision_1(provider_type, get("model_id")):
        # Microsoft-Decision-1 on Foundry: System One on the resource root.
        cfg.setdefault("decision_format", "systemone")
        if cfg["decision_format"] == "systemone":
            cfg.setdefault("decision_path", FOUNDRY_DECISION_PATH)
    elif not cfg.get("decision_format") and provider_type in ("openai", "azure"):
        cfg["decision_format"] = "openai"
    if isinstance(model, dict):
        model["config"] = cfg or None
        model["is_default"] = False
        model["is_small_default"] = False
    else:
        model.config = cfg or None
        model.is_default = False
        model.is_small_default = False


# A model a run could be served by: it and its provider exist and are on.
# For queries that join LLMProvider.
_LIVE_MODEL = (
    LLMModel.deleted_at.is_(None), LLMModel.is_enabled.is_(True),
    LLMProvider.deleted_at.is_(None), LLMProvider.is_enabled.is_(True),
)


def _provider_name_taken(name: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"A provider with the name '{name}' already exists in this organization.",
    )


def _required_provider_name(name) -> str:
    name = (name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Provider name is required.")
    return name


def _check_new_models(models: list[dict] | None) -> None:
    """Refuse a create payload the models table would refuse. A custom model
    may omit its name (_create_models uses the model_id)."""
    seen = set()
    for m in models or []:
        model_id = str(m.get("model_id") or "").strip()
        if not model_id:
            raise HTTPException(status_code=400, detail="Every model needs a model_id.")
        if not m.get("is_custom") and not str(m.get("name") or "").strip():
            raise HTTPException(status_code=400, detail=f"Model '{model_id}' needs a name.")
        if model_id in seen:
            raise HTTPException(status_code=400, detail=f"Model '{model_id}' is listed more than once.")
        seen.add(model_id)


class LLMService:
    def __init__(self):
        pass

    async def get_providers(
        self, 
        db: AsyncSession, 
        organization: Organization,
        current_user: User
    ):
        """Get all LLM providers for an organization"""
        result = await db.execute(
            select(LLMProvider)
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)
            .filter(LLMProvider.is_enabled == True)
        )
        return result.unique().scalars().all()

    async def get_available_providers(
        self, 
        db: AsyncSession, 
        organization: Organization,
        current_user: User
    ):
        return LLM_PROVIDER_DETAILS
    
    async def get_available_models(
        self, 
        db: AsyncSession, 
        organization: Organization,
        current_user: User
    ):
        return LLM_MODEL_DETAILS

    async def create_provider(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        provider_data
    ):
        """Create a new custom LLM provider"""
        # Capture identifiers up front. After a failed commit + rollback the ORM
        # objects get expired, and touching their attributes would trigger a lazy
        # (sync) DB load outside the greenlet context -> MissingGreenlet.
        org_id = organization.id
        provider_name = provider_data.name = _required_provider_name(provider_data.name)
        logger.info("Creating LLM provider: name=%s, type=%s, org_id=%s, user_id=%s", provider_name, provider_data.provider_type, org_id, current_user.id)

        models = provider_data.models
        del provider_data.models
        del provider_data.config
        credentials = provider_data.credentials
        del provider_data.credentials

        # Reject decision models on providers with no decision API before
        # anything is persisted.
        _check_new_models(models)
        for m in models or []:
            _prepare_model_kind(provider_data.provider_type, m)
            if "config" in m:
                m["config"] = _without_proxy_facts(m["config"])

        provider = LLMProvider(**provider_data.dict())
        self._set_provider_credentials(provider, credentials)

        provider.organization_id = organization.id

        if provider.provider_type == LITELLM_PROVIDER_TYPE:
            # Read the proxy before anything is saved: a refused key creates
            # nothing. Also with no models: what it lists now is "seen", so a
            # later automatic sync adds only models that arrive after this.
            from app.services.litellm_sync_service import litellm_sync_service
            models = await litellm_sync_service.prepare_new_provider(provider, models)

        # Flush the provider first so duplicate name errors are caught cleanly
        # here. _create_models commits provider and models together: a refused
        # model leaves no half-created provider holding the name.
        await self._release_deleted_provider_name(db, org_id, provider_name)
        db.add(provider)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            logger.warning("Duplicate LLM provider name: name=%s, org_id=%s", provider_name, org_id)
            raise HTTPException(
                status_code=409,
                detail=f"A provider named '{provider_name}' already exists in this organization. Please choose a different name."
            )

        # Now create the models for this provider (commits internally)
        await self._create_models(db, organization, provider, current_user, models)
        await db.refresh(provider)

        logger.info("LLM provider created: id=%s, name=%s, type=%s, org_id=%s", provider.id, provider.name, provider.provider_type, organization.id)

        # Telemetry: LLM provider created
        try:
            await telemetry.capture(
                "llm_provider_created",
                {
                    "provider_type": provider.provider_type,
                    "is_preset": bool(getattr(provider, "is_preset", False)),
                    "num_models": len(models or []),
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_provider.created",
                user_id=str(current_user.id),
                resource_type="llm_provider",
                resource_id=str(provider.id),
                details={"name": provider.name, "provider_type": provider.provider_type},
            )
        except Exception:
            pass

        return provider

    async def update_provider(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        provider_id: str,
        provider_data,
        *,
        as_manager: bool = False,
    ):
        """Update provider settings.

        ``as_manager``: the caller manages this provider but is not an org LLM
        admin. They may change its name, credentials and connection settings,
        and turn its existing models on or off (a model they turn on starts
        restricted), but not add models or change pricing — see
        ``_update_models``."""
        # Captured up front: a rollback expires the ORM objects (see create_provider).
        org_id = organization.id
        logger.info("Updating LLM provider: provider_id=%s, org_id=%s, user_id=%s", provider_id, org_id, current_user.id)
        provider = await db.execute(
            select(LLMProvider).filter(
                LLMProvider.id == provider_id,
                LLMProvider.organization_id == organization.id
            )
        )
        provider = provider.unique().scalar_one_or_none()
        
        if not provider:
            raise HTTPException(status_code=404, detail="Provider not found")
        
        if provider.is_preset:
            raise HTTPException(status_code=400, detail="Cannot update preset providers")

        update_data = provider_data.dict(exclude_unset=True)
        models = provider_data.models
        del provider_data.models

        credentials = update_data.pop('credentials', None)
        new_name = provider.name
        if update_data.get("name") is not None:
            new_name = _required_provider_name(update_data["name"])
        if new_name != provider.name:
            # Refuse a taken name before any model is written. The commit below
            # still catches a name taken meanwhile, and rolls the models back.
            taken = await db.scalar(select(LLMProvider.id).where(
                LLMProvider.organization_id == org_id,
                LLMProvider.id != provider.id,
                LLMProvider.name == new_name,
                LLMProvider.deleted_at.is_(None),
            ).limit(1))
            if taken:
                raise _provider_name_taken(new_name)

        await self._update_models(db, organization, provider, current_user, models, as_manager=as_manager)

        # Which connection settings changed (keys only, never values), so the
        # audit trail shows who pointed a provider somewhere new.
        before_config = dict(provider.additional_config or {})
        before_secret = (provider.api_key, provider.api_secret, provider.extra_secrets)
        # Allow updating provider additional_config (e.g., base_url) without requiring api_key
        if credentials is not None:
            self._set_provider_credentials(provider, credentials)
        after_config = dict(provider.additional_config or {})
        # A stored key is bound to where it was saved for (same rule as
        # test_connection). A provider manager who points the provider somewhere
        # new must enter the key again, or the org's stored secret would be
        # sent to a destination they chose.
        if as_manager and _host_identity_change(provider.provider_type, before_config, after_config):
            await db.rollback()
            raise AppError.forbidden(
                ErrorCode.LLM_PROVIDER_HOST_IDENTITY_ADMIN_ONLY,
                "This provider signs in with the server's own cloud identity. Only an admin can change where it connects or switch it to that sign-in.",
            )
        moved = _config_moved(before_config, after_config, _DESTINATION_CONFIG_KEYS)
        rebound = as_manager and _config_moved(
            before_config, after_config, _MANAGER_REBIND_CONFIG_KEYS.get(provider.provider_type, {})
        )
        if as_manager and (moved or rebound) and any(before_secret):
            # Like test_connection: no stored secret survives the move. Both
            # slots are cleared and rebuilt from this submission alone (the
            # credential merge would otherwise keep whichever one was omitted),
            # then checked against what the provider's auth mode needs.
            provider.api_key = None
            provider.api_secret = None
            provider.extra_secrets = None
            self._set_provider_credentials(provider, credentials or {})
            if provider.api_key is None:
                # Nothing submitted: store empty credentials (as for a provider
                # created without a key) so modes that need none still decrypt.
                provider.encrypt_credentials(None, None)
            missing = self._missing_secrets_for_auth_mode(provider)
            if missing:
                await db.rollback()
                raise AppError.bad_request(
                    ErrorCode.LLM_PROVIDER_KEY_REQUIRED_FOR_NEW_DESTINATION,
                    "Enter the API key again when changing where this provider connects.",
                    missing=", ".join(missing),
                )
        changed_settings = sorted(
            k for k in set(before_config) | set(after_config) if before_config.get(k) != after_config.get(k)
        )
        secret_changed = before_secret != (provider.api_key, provider.api_secret, provider.extra_secrets)
        auto_sync_disabled = False
        headers_changed = before_config.get("headers") != after_config.get("headers")
        if as_manager and (moved or secret_changed or headers_changed) and provider.provider_type == LITELLM_PROVIDER_TYPE:
            # Automatic sync imports models and prices, which a manager may not
            # do; it stays off until an admin approves the new proxy or key.
            # Static headers count: an Authorization header replaces the key.
            from app.services.litellm_sync_service import disable_auto_sync
            auto_sync_disabled = disable_auto_sync(provider)

        if new_name != provider.name:
            await self._release_deleted_provider_name(db, org_id, new_name)
            provider.name = new_name
        db.add(provider)
        try:
            await db.commit()
            await db.refresh(provider)
        except IntegrityError:
            await db.rollback()
            logger.warning("Duplicate LLM provider name on update: name=%s, org_id=%s", new_name, org_id)
            raise _provider_name_taken(new_name)

        logger.info("LLM provider updated: id=%s, name=%s, type=%s, org_id=%s", provider.id, provider.name, provider.provider_type, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_provider.updated",
                user_id=str(current_user.id),
                resource_type="llm_provider",
                resource_id=str(provider.id),
                details={"name": provider.name, "provider_type": provider.provider_type,
                         "as_provider_manager": bool(as_manager),
                         # "key_rotated", not "credentials_*": the audit
                         # sanitizer blanks any credential-named key.
                         "key_rotated": bool(secret_changed),
                         "settings_changed": changed_settings,
                         **({"litellm_auto_sync_disabled": True} if auto_sync_disabled else {})},
            )
        except Exception:
            pass

        return provider
    
    async def create_model(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model,
    ) -> LLMModel:
        """Create a single (typically custom) model under one of the org's
        providers.

        The route POST /llm/models has called this since it existed, but the
        method itself was never implemented — every custom-model creation
         500'd with AttributeError. The normal UI flow creates models inside
        the provider payload (_create_models), which is why nobody noticed.

        Default handling mirrors _create_models: making this model the default
        (or small default) clears the flag from whichever model held it.
        """
        from fastapi import HTTPException

        provider = (await db.execute(
            select(LLMProvider)
            .filter(LLMProvider.id == str(model.provider_id))
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)  # noqa: E711
        )).unique().scalar_one_or_none()
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        if provider.provider_type == "tinker":
            raise HTTPException(400, "Deploy a trained model through Models")
        _prepare_model_kind(provider.provider_type, model)
        is_transcription = (getattr(model, "model_kind", None) or "chat") == TRANSCRIPTION_KIND
        if is_transcription:
            from app.services import voice_transcription
            if provider.provider_type not in voice_transcription.TRANSCRIPTION_PROVIDER_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail="Transcription models can be added to OpenAI and Azure providers only.",
                )
            if model.is_default or model.is_small_default:
                raise HTTPException(
                    status_code=400,
                    detail="Transcription models cannot be set as the default or small default model.",
                )

        dup = (await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.provider_id == provider.id)
            .filter(LLMModel.model_id == model.model_id)
            .filter(LLMModel.deleted_at == None)  # noqa: E711
        )).unique().scalars().first()
        if dup is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Model '{model.model_id}' already exists on this provider",
            )

        if is_transcription:
            # The model is saved enabled, and an enabled transcription model is
            # one that answers: voice messages would otherwise fail one by one.
            tested = await voice_transcription.test_unsaved(provider, model.model_id)
            if not tested["success"]:
                raise HTTPException(status_code=400, detail=tested["message"])

        if model.is_default:
            for row in (await db.execute(
                select(LLMModel)
                .filter(LLMModel.organization_id == organization.id)
                .filter(LLMModel.is_default == True)  # noqa: E712
            )).unique().scalars().all():
                row.is_default = False
        if model.is_small_default:
            for row in (await db.execute(
                select(LLMModel)
                .filter(LLMModel.organization_id == organization.id)
                .filter(LLMModel.is_small_default == True)  # noqa: E712
            )).unique().scalars().all():
                row.is_small_default = False

        row = LLMModel(
            # Display name is user-supplied for custom models; blank falls back
            # to the model_id (the column is NOT NULL). See update_model for the
            # rename path and why presets don't get one.
            name=(model.name or "").strip() or model.model_id,
            model_id=model.model_id,
            provider_id=provider.id,
            organization_id=organization.id,
            is_custom=bool(getattr(model, "is_custom", True)),
            is_preset=False,
            is_enabled=True,
            is_default=bool(model.is_default),
            is_small_default=bool(model.is_small_default),
            supports_vision=bool(getattr(model, "supports_vision", False)),
            supports_vision_override=getattr(model, "supports_vision_override", None),
            supports_image_generation=bool(getattr(model, "supports_image_generation", False)),
            supports_image_generation_override=getattr(model, "supports_image_generation_override", None),
            context_window_tokens=getattr(model, "context_window_tokens", None),
            context_window_tokens_override=getattr(model, "context_window_tokens_override", None),
            max_output_tokens=getattr(model, "max_output_tokens", None),
            input_cost_per_million_tokens_usd=getattr(model, "input_cost_per_million_tokens_usd", None),
            output_cost_per_million_tokens_usd=getattr(model, "output_cost_per_million_tokens_usd", None),
            # Model-specific config (e.g. an explicit sampling temperature) —
            # update_model already accepts and merges this; creation should too.
            config=_without_proxy_facts(dict(getattr(model, "config", None) or {})) or None,
            model_kind=getattr(model, "model_kind", None) or "chat",
        )
        # Same NULL-window guard as _create_models: a custom model with no
        # explicit size gets the conservative default, never NULL.
        if row.is_custom and row.context_window_tokens is None and not is_transcription:
            row.context_window_tokens = DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row

    async def voice_transcription_status(self, db: AsyncSession, organization: Organization) -> dict:
        """The voice-message model choice and what it resolves to (see
        app.services.voice_transcription)."""
        from app.services import voice_transcription as voice

        # A transcription model the catalog brings is there before anyone has
        # opened a model list (the usual moment of the sync).
        await self._sync_catalog_models(db, organization)
        models = await voice.enabled_transcription_models(db, str(organization.id))
        setting = await voice.voice_setting(db, str(organization.id))
        effective = voice.choose(setting, models)
        return {
            "setting": setting,
            "effective_model_id": str(effective.id) if effective else None,
            "automatic_model_id": str(models[0].id) if models else None,
            # A chosen model that was disabled or removed: voice is off until
            # the admin picks again.
            "setting_unavailable": bool(setting and setting != voice.VOICE_OFF and effective is None),
            "models": [
                {"id": str(m.id), "name": m.name, "model_id": m.model_id,
                 "provider_name": m.provider.name, "provider_type": m.provider.provider_type}
                for m in models
            ],
            "suggestions": voice.MODEL_SUGGESTIONS,
        }

    async def test_transcription_model(
        self, db: AsyncSession, organization: Organization, provider_id: str, model_id: str,
    ) -> dict:
        from app.services import voice_transcription as voice

        provider = (await db.execute(
            select(LLMProvider)
            .filter(LLMProvider.id == str(provider_id))
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)  # noqa: E711
        )).unique().scalar_one_or_none()
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        if provider.provider_type not in voice.TRANSCRIPTION_PROVIDER_TYPES:
            return {"success": False, "transcript": None,
                    "message": "Transcription models can be added to OpenAI and Azure providers only."}
        return await voice.test_unsaved(provider, model_id)

    async def update_model(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        model_data,
    ) -> LLMModel:
        """Update a model's editable fields (name, model_id, config).

        Like create_model, the route PATCH /llm/models/{model_id} predates the
        implementation — it used to 500 with AttributeError. Config keys are
        merged (not replaced) so e.g. routing_hint survives an unrelated update.

        Renaming is limited to custom models on purpose. A preset's name is
        catalog-owned: _apply_catalog_model_details reassigns it from
        LLM_MODEL_DETAILS on every _sync_provider_with_latest_models pass, which
        get_models runs on each models-list load — so a preset rename would be
        silently reverted within seconds. Rejecting it is honest; accepting it
        would look like it worked. A blank name resets a custom model back to
        its model_id rather than violating the NOT NULL column.

        Editing model_id is narrower still: only a custom model on an
        EDITABLE_MODEL_ID_PROVIDER_TYPES provider, where the id names something
        the admin created (an Azure deployment, a Bedrock model/inference
        profile, a self-hosted model) rather than a catalog entry. Elsewhere the
        id is the catalog key that _apply_catalog_model_details matches on, so
        changing it would silently detach the row from its pricing and context
        window. Both fields are applied against the pre-update model_id, so a
        single request can rename and re-point a model at once.
        """
        model = await self._get_owned_model(db, organization, model_id)

        data = model_data.dict(exclude_unset=True)
        if set(data.get("config") or {}) & {"training_agent_ids", "training_harness_id", "base_model"}:
            raise HTTPException(400, "Training provenance is immutable")
        new_model_id = None
        if "model_id" in data:
            new_model_id = await self._validated_new_model_id(db, organization, model, data["model_id"])
        if "name" in data:
            if not model.is_custom:
                raise HTTPException(
                    status_code=400,
                    detail="Only custom models can be renamed; preset names come from the model catalog",
                )
            model.name = (data["name"] or "").strip() or (new_model_id or model.model_id)
        if new_model_id is not None:
            # A custom model created without a display name got its model_id as
            # the name (see create_model). Keep that fallback in sync instead of
            # leaving the row labelled with the id it no longer uses — unless
            # this request also set a name, which wins.
            if "name" not in data and model.name == model.model_id:
                model.name = new_model_id
            model.model_id = new_model_id
            # What the proxy reported was about the old id.
            model.config = _without_proxy_facts(model.config)
            # Re-pointing the id is the remedy for a deployment name that does
            # not resolve, and that failure classifies as model_not_found, which
            # opens a *sticky* fallback breaker keyed by this row's db id — an id
            # the edit leaves untouched. Clear it here so the corrected model is
            # eligible again at once, rather than being skipped as a fallback or
            # routing candidate for the remainder of the cooldown, which reads
            # from the admin's side as the fix not having taken.
            try:
                from app.ai.llm.fallback import breaker as _breaker
                _breaker.clear_model(str(model.id))
            except Exception:
                logger.warning(
                    "Failed to clear fallback breaker after model_id edit: model=%s",
                    model.id, exc_info=True,
                )
        if data.get("config") is not None:
            # Reassign (not mutate) so SQLAlchemy detects the JSON change.
            model.config = {**dict(model.config or {}), **_without_proxy_facts(data["config"])}
        db.add(model)
        await db.commit()
        await db.refresh(model)

        logger.info("LLM model updated: id=%s, model_id=%s, fields=%s, org_id=%s", model.id, model.model_id, list(data.keys()), organization.id)
        return model

    async def delete_model(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
    ):
        """Soft-delete a model.

        Like create_model, the route DELETE /llm/models/{model_id} predates the
        implementation — it used to 500 with AttributeError. Guards:
        - default / small-default models can't be deleted (something must serve
          requests; make another model the default first);
        - preset-catalog models on a PRESET provider can't be deleted, because
          _sync_provider_with_latest_models recreates any catalog model missing
          from the provider on the next models fetch. User-added providers are
          never synced, so their models (preset-catalog or custom) delete fine.
        """
        model = await self._get_owned_model(db, organization, model_id)
        if model.deleted_at is not None:
            raise HTTPException(status_code=404, detail="Model not found")

        if (model.config or {}).get("training_agent_ids"):
            raise HTTPException(409, "Retire the model in Agents first")
        if model.is_default or model.is_small_default:
            raise HTTPException(
                status_code=400,
                detail="Cannot delete the default or small default model. Make another model the default first.",
            )
        await self._ensure_not_group_default(db, organization, [str(model.id)])

        provider = (await db.execute(
            select(LLMProvider).filter(LLMProvider.id == model.provider_id)
        )).unique().scalar_one_or_none()
        if provider is not None and provider.is_preset and model.is_preset:
            raise HTTPException(
                status_code=400,
                detail="Models of a preset provider are managed by the catalog and cannot be deleted. Disable the model instead.",
            )

        self._soft_delete_model(db, model)
        await db.commit()

        logger.info("LLM model deleted: id=%s, name=%s, model_id=%s, org_id=%s", model.id, model.name, model.model_id, organization.id)
        return {"message": "Model deleted successfully"}

    @staticmethod
    def _soft_delete_model(db: AsyncSession, model: LLMModel) -> None:
        """Take a model out of every picker and list; its usage history stays."""
        model.deleted_at = datetime.now()
        model.is_enabled = False
        db.add(model)

    async def get_model_by_id(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        *,
        agents=None,
    ):
        """Get a model by id. ``agents``: the agents of the chat it will run in.

        Enforces per-model access control: a restricted model the current user
        has no grant for is rejected with 403 (the security boundary — callers
        select models by id straight from the request).
        """
        model = await db.execute(
            select(LLMModel).filter(LLMModel.id == model_id).filter(LLMModel.organization_id == organization.id)
        )
        model = model.scalar_one_or_none()
        if model is not None and (model.config or {}).get("training_agent_ids") and (
            not current_user or model.deleted_at or not model.is_enabled or model.provider.deleted_at or not model.provider.is_enabled
        ):
            raise HTTPException(403, "Trained model unavailable")
        if model is not None and current_user is not None:
            from app.core.permission_resolver import user_can_use_model
            if not await user_can_use_model(db, current_user.id, organization.id, model):
                raise HTTPException(status_code=403, detail="You do not have access to this model")
        # Every caller selects the model a chat/run executes on.
        if model is not None and not await _allow_agent_model(db, organization, current_user, model, agents):
            _reject_image_model(model)
        return model

    async def _validated_new_model_id(
        self,
        db: AsyncSession,
        organization: Organization,
        model: LLMModel,
        raw_model_id,
    ) -> "str | None":
        """Vet a requested model_id change, returning None when it is a no-op.

        Guards mirror create_model: non-blank, and unique among the live models
        of the same provider (the pair is what create_model rejects duplicates
        on, so an edit must not be able to sneak past it).
        """
        candidate = (raw_model_id or "").strip()
        if not candidate:
            raise AppError.bad_request(
                ErrorCode.LLM_MODEL_ID_REQUIRED, "Model ID cannot be empty"
            )
        if candidate == model.model_id:
            return None

        provider = await db.get(LLMProvider, model.provider_id) if model.provider_id else None
        provider_type = getattr(provider, "provider_type", None)
        if not model.is_custom or provider_type not in EDITABLE_MODEL_ID_PROVIDER_TYPES:
            raise AppError.bad_request(
                ErrorCode.LLM_MODEL_ID_NOT_EDITABLE,
                "Only custom models on Azure, AWS Bedrock or custom (OpenAI-compatible) "
                "providers can have their model ID edited",
            )

        dup = (await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.provider_id == model.provider_id)
            .filter(LLMModel.model_id == candidate)
            .filter(LLMModel.id != model.id)
            .filter(LLMModel.deleted_at == None)  # noqa: E711
        )).unique().scalars().first()
        if dup is not None:
            raise AppError.conflict(
                ErrorCode.LLM_MODEL_ID_DUPLICATE,
                f"Model '{candidate}' already exists on this provider",
                model_id=candidate,
            )
        return candidate

    async def _get_owned_model(
        self,
        db: AsyncSession,
        organization: Organization,
        model_id: str,
    ) -> LLMModel:
        """Load a model scoped to the org without access enforcement (admin path)."""
        result = await db.execute(
            select(LLMModel).filter(
                LLMModel.id == model_id,
                LLMModel.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = result.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        return model

    async def get_model_access(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
    ):
        """Return restriction state + the principals granted `use` on a model."""
        from app.models.resource_grant import ResourceGrant
        from app.models.user import User as UserModel
        from app.models.group import Group
        from app.models.role import Role

        model = await self._get_owned_model(db, organization, model_id)

        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.resource_type == "llm_model",
                ResourceGrant.resource_id == str(model.id),
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.deleted_at.is_(None),
            )
        )
        grants = result.scalars().all()

        user_ids = [g.principal_id for g in grants if g.principal_type == "user"]
        group_ids = [g.principal_id for g in grants if g.principal_type == "group"]
        role_ids = [g.principal_id for g in grants if g.principal_type == "role"]

        user_names: dict = {}
        if user_ids:
            r = await db.execute(select(UserModel.id, UserModel.name, UserModel.email).where(UserModel.id.in_(user_ids)))
            for uid, name, email in r.all():
                user_names[uid] = name or email or uid
        group_names: dict = {}
        if group_ids:
            r = await db.execute(select(Group.id, Group.name).where(Group.id.in_(group_ids)))
            for gid, name in r.all():
                group_names[gid] = name
        role_names: dict = {}
        if role_ids:
            r = await db.execute(select(Role.id, Role.name).where(Role.id.in_(role_ids)))
            for rid, name in r.all():
                role_names[rid] = name

        def _name(g):
            if g.principal_type == "group":
                return group_names.get(g.principal_id)
            if g.principal_type == "role":
                return role_names.get(g.principal_id)
            return user_names.get(g.principal_id)

        default_for_groups = await self._groups_defaulting_to(db, organization, [str(model.id)])

        return {
            "model_id": str(model.id),
            "is_restricted": bool(getattr(model, "is_restricted", False)),
            "is_default": bool(model.is_default),
            "is_small_default": bool(model.is_small_default),
            # Groups whose members get this model as their default (and so may
            # use it even while restricted).
            "default_for_groups": [
                {"group_id": str(g.id), "group_name": g.name,
                 "is_default": str(g.default_llm_model_id or "") == str(model.id),
                 "is_small_default": str(g.small_default_llm_model_id or "") == str(model.id)}
                for g in default_for_groups
            ],
            "members": [
                {
                    "grant_id": g.id,
                    "principal_type": g.principal_type,
                    "principal_id": g.principal_id,
                    "principal_name": _name(g),
                }
                for g in grants
            ],
        }

    async def set_model_restricted(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        is_restricted: bool,
    ):
        """Toggle whether a model is access-restricted."""
        # Org defaults may be restricted too: members who can't use a
        # restricted org default inherit their group default instead (see
        # resolve_inherited_default). get_default_coverage reports anyone left
        # without one so the admin UI can warn.
        model = await self._get_owned_model(db, organization, model_id)
        model.is_restricted = is_restricted
        db.add(model)
        await db.commit()

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.restriction_changed",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "is_restricted": is_restricted},
            )
        except Exception:
            pass
        return {"success": True, "is_restricted": is_restricted}

    async def add_model_access(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        principal_type: str,
        principal_id: str,
    ):
        """Grant a user/group/role `use` access to a restricted model."""
        from app.models.resource_grant import ResourceGrant

        if principal_type not in ("user", "group", "role"):
            raise HTTPException(status_code=400, detail="Invalid principal_type")

        model = await self._get_owned_model(db, organization, model_id)

        existing = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.resource_type == "llm_model",
                ResourceGrant.resource_id == str(model.id),
                ResourceGrant.principal_type == principal_type,
                ResourceGrant.principal_id == principal_id,
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.deleted_at.is_(None),
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Access grant already exists")

        grant = ResourceGrant(
            organization_id=str(organization.id),
            resource_type="llm_model",
            resource_id=str(model.id),
            principal_type=principal_type,
            principal_id=principal_id,
            permissions=["use"],
        )
        db.add(grant)
        await db.commit()
        await db.refresh(grant)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.access_granted",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"principal_type": principal_type, "principal_id": principal_id},
            )
        except Exception:
            pass
        return {"grant_id": grant.id, "principal_type": principal_type, "principal_id": principal_id}

    async def remove_model_access(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        grant_id: str,
    ):
        """Revoke a `use` grant from a model."""
        from app.models.resource_grant import ResourceGrant

        model = await self._get_owned_model(db, organization, model_id)
        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.id == grant_id,
                ResourceGrant.resource_type == "llm_model",
                ResourceGrant.resource_id == str(model.id),
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.deleted_at.is_(None),
            )
        )
        grant = result.scalar_one_or_none()
        if not grant:
            raise HTTPException(status_code=404, detail="Access grant not found")

        await db.delete(grant)
        await db.commit()

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.access_revoked",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"principal_type": grant.principal_type, "principal_id": grant.principal_id},
            )
        except Exception:
            pass
        return {"success": True}

    async def _groups_defaulting_to(self, db: AsyncSession, organization: Organization, model_ids: list):
        """Groups in the org that use any of these models as default or small default."""
        from app.models.group import Group
        from sqlalchemy import or_
        if not model_ids:
            return []
        result = await db.execute(
            select(Group)
            .where(
                Group.organization_id == str(organization.id),
                or_(Group.default_llm_model_id.in_(model_ids), Group.small_default_llm_model_id.in_(model_ids)),
            )
            .order_by(Group.name.asc())
        )
        return list(result.scalars().unique().all())

    async def _ensure_not_group_default(self, db: AsyncSession, organization: Organization, model_ids: list):
        """Refuse to delete/disable a model that a group still uses as its default."""
        groups = await self._groups_defaulting_to(db, organization, model_ids)
        if groups:
            names = ", ".join(g.name for g in groups)
            raise AppError.bad_request(
                ErrorCode.LLM_MODEL_IS_GROUP_DEFAULT,
                f"This model is the default for group(s): {names}. Change their default first.",
                groups=names,
            )

    def _group_defaults_row(self, group, models_by_id: dict) -> dict:
        def _m(mid):
            m = models_by_id.get(str(mid)) if mid else None
            return {"id": str(m.id), "name": m.name or m.model_id} if m is not None else None
        return {
            "group_id": str(group.id),
            "group_name": group.name,
            "default_llm_model_id": group.default_llm_model_id,
            "small_default_llm_model_id": group.small_default_llm_model_id,
            "default_llm_priority": group.default_llm_priority if group.default_llm_priority is not None else 100,
            "default_model": _m(group.default_llm_model_id),
            "small_default_model": _m(group.small_default_llm_model_id),
        }

    async def list_group_defaults(
        self, db: AsyncSession, organization: Organization, current_user: User, group_ids=None,
    ):
        """Groups in the org with their LLM defaults and priority — every group,
        or only ``group_ids`` (a group manager sees the groups they manage)."""
        from app.models.group import Group
        stmt = select(Group).where(Group.organization_id == str(organization.id))
        if group_ids is not None:
            if not group_ids:
                return []
            stmt = stmt.where(Group.id.in_([str(g) for g in group_ids]))
        groups = (await db.execute(
            stmt.order_by(Group.default_llm_priority.asc(), Group.name.asc())
        )).scalars().unique().all()
        ids = {str(i) for g in groups for i in (g.default_llm_model_id, g.small_default_llm_model_id) if i}
        models_by_id = {}
        if ids:
            rows = (await db.execute(
                select(LLMModel).filter(LLMModel.id.in_(ids), LLMModel.organization_id == organization.id)
            )).scalars().unique().all()
            models_by_id = {str(m.id): m for m in rows}
        return [self._group_defaults_row(g, models_by_id) for g in groups]

    async def _group_usable_without_default(self, db: AsyncSession, organization: Organization, group_id: str):
        """A predicate over models: may this group's members use the model
        without it being the group's default (open, or granted to the group or
        to a role assigned to the group)?"""
        from app.core.permission_resolver import (
            group_granted_model_ids, llm_access_control_active, model_open_to_all,
        )
        if not llm_access_control_active():
            return lambda m: True
        all_models, granted = await group_granted_model_ids(db, str(organization.id), str(group_id))
        return lambda m: all_models or model_open_to_all(m) or str(m.id) in granted

    async def _live_chat_models(self, db: AsyncSession, organization: Organization):
        result = await db.execute(
            select(LLMModel)
            .join(LLMModel.provider)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.deleted_at == None)  # noqa: E711
            .filter(LLMModel.is_enabled == True)  # noqa: E712
            .filter(LLMModel.supports_image_generation == False)  # noqa: E712
            .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
            .filter(LLMProvider.deleted_at == None)  # noqa: E711
            .filter(LLMProvider.is_enabled == True)  # noqa: E712
        )
        return list(result.unique().scalars().all())

    async def group_default_choices(
        self, db: AsyncSession, organization: Organization, group_id: str, *, as_manager: bool,
    ):
        """The models that may be picked as this group's default / small default.

        An org LLM admin may pick any live chat model (picking a restricted one
        gives the group access to it). A group manager may only pick models the
        group can already use without the default, so a default never widens
        what the group may use.
        """
        from app.models.group import Group
        group = (await db.execute(
            select(Group).where(Group.id == str(group_id), Group.organization_id == str(organization.id))
        )).scalars().first()
        if group is None:
            raise HTTPException(status_code=404, detail="Group not found")
        models = await self._live_chat_models(db, organization)
        if as_manager:
            usable = await self._group_usable_without_default(db, organization, group.id)
            models = [m for m in models if usable(m)]
        models.sort(key=lambda m: ((getattr(m.provider, "name", "") or "").lower(), (m.name or m.model_id).lower()))
        return [
            {
                "id": str(m.id),
                "name": m.name or m.model_id,
                "model_id": m.model_id,
                "provider_name": getattr(m.provider, "name", None),
                "provider_type": getattr(m.provider, "provider_type", None),
                "is_restricted": bool(getattr(m, "is_restricted", False)),
            }
            for m in models
        ]

    async def set_group_defaults(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        group_id: str,
        fields: dict,
        *,
        as_manager: bool = False,
    ):
        """Set a group's default / small default model and priority.

        ``fields`` holds only the keys the caller sent; a None model id clears
        it (the group then inherits the org default). Setting a model makes it
        usable by the group's members even when restricted.

        ``as_manager``: the caller is a manager of this group, not an org LLM
        admin. They may change the default and small default only, and only to
        a model the group can already use without the default (or keep the
        current value); the priority decides between groups and stays admin-only.
        """
        from app.models.group import Group
        group = (await db.execute(
            select(Group).where(Group.id == group_id, Group.organization_id == str(organization.id))
        )).scalars().first()
        if group is None:
            raise HTTPException(status_code=404, detail="Group not found")

        if as_manager and fields.get("default_llm_priority") is not None \
                and int(fields["default_llm_priority"]) != (group.default_llm_priority if group.default_llm_priority is not None else 100):
            raise AppError.forbidden(
                ErrorCode.LLM_GROUP_DEFAULT_PRIORITY_ADMIN_ONLY,
                "Only an admin can change a group's priority.",
            )
        usable = await self._group_usable_without_default(db, organization, group.id) if as_manager else None

        for key in ("default_llm_model_id", "small_default_llm_model_id"):
            if key not in fields:
                continue
            mid = fields[key]
            if mid:
                model = await self._live_chat_model(db, organization, mid)
                if model is None:
                    raise AppError.bad_request(
                        ErrorCode.LLM_GROUP_DEFAULT_INVALID,
                        "The model must exist in this organization, be enabled, and be a chat model.",
                    )
                unchanged = str(getattr(group, key) or "") == str(model.id)
                if usable is not None and not unchanged and not usable(model):
                    raise AppError.forbidden(
                        ErrorCode.LLM_GROUP_DEFAULT_NOT_AVAILABLE,
                        "This group can't use that model. Ask an admin to give the group access first.",
                    )
                setattr(group, key, str(model.id))
            else:
                setattr(group, key, None)
        if not as_manager and "default_llm_priority" in fields and fields["default_llm_priority"] is not None:
            group.default_llm_priority = int(fields["default_llm_priority"])

        db.add(group)
        await db.commit()
        await db.refresh(group)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="group.llm_defaults_changed",
                user_id=str(current_user.id),
                resource_type="group",
                resource_id=str(group.id),
                details={**{k: fields[k] for k in fields}, "as_group_manager": bool(as_manager)},
            )
        except Exception:
            pass

        ids = [i for i in (group.default_llm_model_id, group.small_default_llm_model_id) if i]
        models_by_id = {}
        if ids:
            rows = (await db.execute(select(LLMModel).filter(LLMModel.id.in_(ids)))).scalars().unique().all()
            models_by_id = {str(m.id): m for m in rows}
        return self._group_defaults_row(group, models_by_id)

    async def get_default_coverage(self, db: AsyncSession, organization: Organization, current_user: User):
        """Members who inherit no proper default.

        For every active member, resolve the default they inherit (group →
        org). Anyone who only gets the "first model they may use" fallback, or
        no model at all, is listed so admins can fix the gap (typically: the
        org default is restricted and the member's groups have no default).
        Personal preferences are ignored — they can go stale at any time.
        """
        from app.models.membership import Membership
        from app.models.user import User as UserModel
        rows = (await db.execute(
            select(UserModel)
            .join(Membership, Membership.user_id == UserModel.id)
            .where(
                Membership.organization_id == str(organization.id),
                Membership.deleted_at.is_(None),
            )
            .order_by(UserModel.email.asc())
        )).scalars().unique().all()
        uncovered = []
        for u in rows:
            resolved = await self.resolve_inherited_default(db, organization, u)
            if resolved["source"] in ("group", "org"):
                continue
            m = resolved["model"]
            uncovered.append({
                "user_id": str(u.id),
                "name": u.name or u.email,
                "email": u.email,
                "fallback_model": ({"id": str(m.id), "name": m.name or m.model_id} if m is not None else None),
            })
        return {"members_total": len(rows), "members_without_default": uncovered}

    async def list_models_for_principal(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        principal_type: str,
        principal_id: str,
    ):
        """List restricted models with whether `principal` is granted use of each.

        Powers the role-centric access editor (a role's modal lists the
        restricted models it may use). Only restricted models are returned —
        open models are usable by everyone, so there is nothing to grant.
        """
        from app.models.resource_grant import ResourceGrant

        if principal_type not in ("user", "group", "role"):
            raise HTTPException(status_code=400, detail="Invalid principal_type")

        # All restricted models in the org (admin path — no access filtering).
        result = await db.execute(
            select(LLMModel)
            .join(LLMModel.provider)
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)
            .filter(LLMModel.deleted_at == None)
            .filter(LLMModel.is_restricted == True)
        )
        models = result.unique().scalars().all()

        # Existing grants for this principal across those models.
        model_ids = [str(m.id) for m in models]
        grant_ids: dict = {}
        if model_ids:
            gr = await db.execute(
                select(ResourceGrant).where(
                    ResourceGrant.resource_type == "llm_model",
                    ResourceGrant.resource_id.in_(model_ids),
                    ResourceGrant.principal_type == principal_type,
                    ResourceGrant.principal_id == principal_id,
                    ResourceGrant.organization_id == str(organization.id),
                    ResourceGrant.deleted_at.is_(None),
                )
            )
            for g in gr.scalars().all():
                grant_ids[g.resource_id] = g.id

        return [
            {
                "model_id": str(m.id),
                "name": m.name or m.model_id,
                "provider_name": getattr(getattr(m, "provider", None), "name", "") or "",
                "granted": str(m.id) in grant_ids,
                "grant_id": grant_ids.get(str(m.id)),
            }
            for m in models
        ]

    @staticmethod
    async def _release_deleted_provider_name(db: AsyncSession, organization_id: str, name: str) -> None:
        """Names are unique per organization, deleted providers included. Let a
        new provider take the name of one that was deleted."""
        with db.no_autoflush:  # the taker's row is written after this
            await db.execute(
                update(LLMProvider)
                .where(LLMProvider.organization_id == str(organization_id), LLMProvider.name == name,
                       LLMProvider.deleted_at.is_not(None))
                .values(name=LLMProvider.name + " (deleted " + LLMProvider.id + ")")
                .execution_options(synchronize_session=False)
            )

    async def delete_provider(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        provider_id: str
    ):
        """Delete a custom provider"""
        logger.info("Deleting LLM provider: provider_id=%s, org_id=%s, user_id=%s", provider_id, organization.id, current_user.id)
        provider = await db.execute(
            select(LLMProvider).filter(
                LLMProvider.id == provider_id,
                LLMProvider.organization_id == organization.id
            )
        )
        provider = provider.unique().scalar_one_or_none()
        
        if not provider:
            raise HTTPException(status_code=404, detail="Provider not found")
            
        if provider.is_preset:
            raise HTTPException(status_code=400, detail="Cannot delete preset providers")
        
        models = provider.models
        for model in models:
            if model.is_default or model.is_small_default:
                raise HTTPException(status_code=400, detail="Cannot delete models that are set as default or small default")
        await self._ensure_not_group_default(db, organization, [str(m.id) for m in models])

        provider.deleted_at = datetime.now()
        provider.is_enabled = False

        await self._disable_models(db, organization, provider)
        await self._delete_provider_manager_grants(db, organization, provider.id)

        db.add(provider)
        await db.commit()

        logger.info("LLM provider deleted: id=%s, name=%s, type=%s, org_id=%s", provider.id, provider.name, provider.provider_type, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_provider.deleted",
                user_id=str(current_user.id),
                resource_type="llm_provider",
                resource_id=str(provider.id),
                details={"name": provider.name, "provider_type": provider.provider_type},
            )
        except Exception:
            pass

        return {"message": "Provider deleted successfully"}

    # ── Provider managers (EE llm_access_control) ──────────────────────────
    #
    # An org LLM admin can let a member manage one provider: its name,
    # credentials and connection settings, turning its models on or off, and
    # those models' settings and routing hints. Everything org-wide (defaults,
    # model access, pricing, fallback, the Auto router, adding/removing
    # providers or models) stays with ``manage_llm``. The grant is a
    # ``resource_grants`` row (resource_type "llm_provider", principal = one
    # user, permissions ["manage"]) written only by these methods.

    async def _get_live_provider(self, db: AsyncSession, organization: Organization, provider_id: str) -> LLMProvider:
        provider = (await db.execute(
            select(LLMProvider)
            .filter(LLMProvider.id == str(provider_id))
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)  # noqa: E711
        )).unique().scalar_one_or_none()
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        return provider

    async def _provider_manager_rows(self, db: AsyncSession, organization: Organization, provider_id: str):
        from app.models.resource_grant import ResourceGrant
        return list((await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.resource_type == "llm_provider",
                ResourceGrant.resource_id == str(provider_id),
                ResourceGrant.principal_type == "user",
                ResourceGrant.deleted_at.is_(None),
            )
        )).scalars().all())

    async def list_provider_managers(self, db: AsyncSession, organization: Organization, provider_id: str):
        """The members who manage this provider."""
        await self._get_live_provider(db, organization, provider_id)
        rows = await self._provider_manager_rows(db, organization, provider_id)
        ids = [r.principal_id for r in rows if "manage" in (r.permissions or [])]
        if not ids:
            return []
        users = (await db.execute(select(User).where(User.id.in_(ids)))).scalars().all()
        return sorted(
            ({"user_id": str(u.id), "name": u.name, "email": u.email} for u in users),
            key=lambda u: ((u["name"] or u["email"] or "").lower()),
        )

    async def add_provider_manager(
        self, db: AsyncSession, organization: Organization, current_user: User, provider_id: str, user_id: str,
    ):
        """Make an org member a manager of this provider (idempotent)."""
        from app.models.membership import Membership
        from app.models.resource_grant import ResourceGrant
        from app.core.permission_resolver import invalidate_rbac_memo
        provider = await self._get_live_provider(db, organization, provider_id)
        member_q = select(Membership).where(
            Membership.user_id == str(user_id), Membership.organization_id == str(organization.id),
        )
        if hasattr(Membership, "deleted_at"):
            member_q = member_q.where(Membership.deleted_at.is_(None))
        if (await db.execute(member_q)).scalars().first() is None:
            raise AppError.bad_request(
                ErrorCode.LLM_PROVIDER_MANAGER_NOT_MEMBER,
                "Only a member of this organization can manage a provider.",
            )
        rows = await self._provider_manager_rows(db, organization, provider.id)
        if any(r.principal_id == str(user_id) for r in rows):
            return {"success": True}
        db.add(ResourceGrant(
            organization_id=str(organization.id), resource_type="llm_provider", resource_id=str(provider.id),
            principal_type="user", principal_id=str(user_id), permissions=["manage"],
        ))
        await db.commit()
        invalidate_rbac_memo(db, str(user_id), str(organization.id))
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id), action="llm_provider.manager_added",
                user_id=str(current_user.id), resource_type="llm_provider", resource_id=str(provider.id),
                details={"name": provider.name, "manager_user_id": str(user_id)},
            )
        except Exception:
            pass
        return {"success": True}

    async def remove_provider_manager(
        self, db: AsyncSession, organization: Organization, current_user: User, provider_id: str, user_id: str,
    ):
        from app.core.permission_resolver import invalidate_rbac_memo
        provider = await self._get_live_provider(db, organization, provider_id)
        rows = [r for r in await self._provider_manager_rows(db, organization, provider.id)
                if r.principal_id == str(user_id)]
        for r in rows:
            await db.delete(r)
        await db.commit()
        invalidate_rbac_memo(db, str(user_id), str(organization.id))
        if rows:
            try:
                await audit_service.log(
                    db=db, organization_id=str(organization.id), action="llm_provider.manager_removed",
                    user_id=str(current_user.id), resource_type="llm_provider", resource_id=str(provider.id),
                    details={"name": provider.name, "manager_user_id": str(user_id)},
                )
            except Exception:
                pass
        return {"success": True}

    async def _delete_provider_manager_grants(self, db: AsyncSession, organization: Organization, provider_id: str):
        for r in await self._provider_manager_rows(db, organization, provider_id):
            await db.delete(r)

    async def _check_manager_model_changes(
        self, db: AsyncSession, organization: Organization, provider: LLMProvider, models,
    ) -> None:
        """What a provider manager may change through the provider's model list:
        turn existing models on or off and their per-model settings. Not: add a
        model, change a price, or turn off a model others start on."""
        existing = {str(m.id): m for m in (provider.models or []) if m.deleted_at is None}
        turning_off = []
        for model in models or []:
            # (Soft-deleted ids were already dropped by _update_models; an id
            # from another provider is refused here.)
            if not model.id or str(model.id) not in existing:
                raise AppError.forbidden(
                    ErrorCode.LLM_PROVIDER_MANAGER_ADMIN_ONLY,
                    "Only an admin can add models to a provider.",
                )
            db_model = existing[str(model.id)]
            for field in ("input_cost_per_million_tokens_usd", "output_cost_per_million_tokens_usd"):
                sent = getattr(model, field, None)
                if sent is not None and not db_model.is_preset and sent != getattr(db_model, field):
                    raise AppError.forbidden(
                        ErrorCode.LLM_PROVIDER_MANAGER_ADMIN_ONLY,
                        "Only an admin can change a model's price.",
                    )
            if db_model.is_enabled and not model.is_enabled:
                if db_model.is_default or db_model.is_small_default:
                    raise HTTPException(status_code=400, detail="Cannot disable models that are set as default or small default")
                turning_off.append(str(db_model.id))
        if turning_off:
            await self._ensure_not_group_default(db, organization, turning_off)

    async def managed_provider_ids(self, db: AsyncSession, organization: Organization, user: User) -> set:
        """Ids of the live providers ``user`` manages (not counting org admins).

        Empty when the llm_access_control feature is off (e.g. a lapsed
        license): stored grants then confer nothing, so no delegate keeps write
        access an admin can't see or manage."""
        from app.core.permission_resolver import resolve_permissions, llm_access_control_active
        if not llm_access_control_active():
            return set()
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        ids = {rid for (rtype, rid), perms in resolved.resource_permissions.items()
               if rtype == "llm_provider" and "manage" in perms}
        if not ids:
            return set()
        live = (await db.execute(
            select(LLMProvider.id).filter(
                LLMProvider.id.in_(ids), LLMProvider.organization_id == organization.id,
                LLMProvider.deleted_at == None,  # noqa: E711
            )
        )).scalars().all()
        return {str(i) for i in live}

    async def get_models(
        self, 
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        is_enabled: bool = None,
        kind: str = "chat",
        manage_scope=None,
        include: str | None = None,
    ):
        """Get all LLM models for an organization, optionally filtered by status.

        ``manage_scope`` is for the settings table: "all" (an org LLM admin —
        every model, restricted ones included, without the per-user access
        filter) or a set of provider ids (a provider manager — only those
        providers' models, unfiltered). None is the normal per-user list.

        ``kind`` is "chat" (default — every picker), "decision" (decision models
        only) or "all" (the admin table and name lookups). Decision models are
        excluded server-side so no client picker can offer one for chat.

        ``include`` adds one trained agent model to the chat list, so a chat
        pinned to it can name it. The access filter still applies."""
        await self._sync_catalog_models(db, organization)

        # Get all models with filters
        query = select(LLMModel).join(LLMModel.provider).filter(
            LLMProvider.organization_id == organization.id
        ).filter(
            LLMProvider.deleted_at == None
        ).filter(
            LLMModel.deleted_at == None
        ).filter(
            LLMProvider.is_enabled == True
        )
        return await self._filtered_models(db, organization, current_user, query, is_enabled, kind, manage_scope, include)

    async def _sync_catalog_models(self, db: AsyncSession, organization: Organization) -> None:
        """Bring the organization's providers up to date with the catalog."""
        providers = await db.execute(
            select(LLMProvider)
            .filter(LLMProvider.organization_id == organization.id)
            .filter(LLMProvider.deleted_at == None)
        )
        providers = providers.unique().scalars().all()

        # Sync every provider whose provider_type has catalog entries, so a
        # deployment upgrade's new catalog models reach existing orgs on the
        # next models-list load — customer-created (bring-your-own-key)
        # providers included, not just BOW-managed preset ones. Provider types
        # with no catalog (the OpenAI-compatible "custom" type) have nothing
        # to sync from and are skipped entirely.
        catalog_provider_types = {m["provider_type"] for m in LLM_MODEL_DETAILS}
        for provider in providers:
            if provider.is_preset or provider.provider_type in catalog_provider_types:
                await self._sync_provider_with_latest_models(
                    db, provider, organization,
                    customer_managed=not provider.is_preset,
                )

        await db.commit()

    async def _filtered_models(self, db, organization, current_user, query, is_enabled, kind, manage_scope, include=None):
        if is_enabled is not None:
            query = query.filter(LLMModel.is_enabled == is_enabled)
        if kind == "chat":
            query = query.filter(or_(
                LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS),
                and_(LLMModel.model_kind == "agent", LLMModel.id == include),
            ))
        elif kind == "decision":
            # The general-purpose decision selector cannot bind a per-agent question.
            query = query.filter(LLMModel.model_kind == "decision", LLMProvider.provider_type != "bow_decision")

        if manage_scope is not None and manage_scope != "all":
            ids = [str(i) for i in manage_scope]
            if not ids:
                return []
            query = query.filter(LLMModel.provider_id.in_(ids))

        result = await db.execute(query)
        models = result.unique().scalars().all()

        from app.services.model_training import access
        if not access.enabled(organization.settings):
            models = [m for m in models if not (m.config or {}).get("training_agent_ids")]

        # Per-model access control: hide restricted models the user can't use
        # (a restricted org default included; group defaults count as grants).
        # No-op when the feature is unlicensed (fail open) or nothing is restricted.
        # The management listing skips it: whoever manages a model sees it.
        from app.core.permission_resolver import filter_models_user_can_use
        if current_user is not None and manage_scope is None:
            models = await filter_models_user_can_use(db, current_user.id, organization.id, models)

        # A trained model is only listed for someone who may test it.
        listed = []
        for m in models:
            if m.model_kind != "agent" or kind != "chat" or await _allow_agent_model(
                db, organization, current_user, m, (m.config or {}).get("training_agent_ids") or []
            ):
                listed.append(m)
        models = listed

        # Mark the caller's personal default so clients can preselect it without
        # a second request. Transient attribute (feeds LLMModelSchema.is_user_default),
        # only set when the preferred model survived the access filtering above.
        user_default_id = None
        if current_user is not None:
            user_default_id = await self.get_user_default_model_id(db, organization, current_user)
        visible_ids = {str(m.id) for m in models}
        if user_default_id not in visible_ids:
            user_default_id = None
        # Mark the default the caller inherits without a personal preference
        # (group default → org default → fallback), so pickers preselect the
        # right model and can say where it comes from.
        inherited = {"model": None, "source": None, "group_name": None}
        if current_user is not None:
            try:
                inherited = await self.resolve_inherited_default(db, organization, current_user)
            except Exception:
                logger.exception("inherited default resolution failed; model list unmarked")
        inherited_id = str(inherited["model"].id) if inherited.get("model") is not None else None
        for m in models:
            m.is_user_default = (str(m.id) == user_default_id)
            is_inherited = (str(m.id) == inherited_id)
            m.is_inherited_default = is_inherited
            m.inherited_default_source = inherited.get("source") if is_inherited else None
            m.inherited_default_group_name = inherited.get("group_name") if is_inherited else None

        last_used = {}
        if current_user is not None:
            last_used = await self._last_used_at_by_model(db, organization, current_user, visible_ids)
        for m in models:
            m.last_used_at = last_used.get(str(m.id))

        # Prefer small default models first, then regular default, then by provider/name
        def _sort_key(m):
            try:
                provider_name = getattr(getattr(m, "provider", None), "name", "") or ""
            except Exception:
                provider_name = ""
            model_name = getattr(m, "name", None) or getattr(m, "model_id", "")
            # False > True when cast to int, so invert using not
            return (
                0 if getattr(m, "is_small_default", False) else 1,
                0 if getattr(m, "is_default", False) else 1,
                provider_name.lower(),
                str(model_name).lower(),
            )
        return sorted(models, key=_sort_key)

    async def _last_used_at_by_model(
        self, db: AsyncSession, organization: Organization, current_user: User, model_ids
    ) -> dict:
        """{llm_model_id: when this user last chatted on that model}.

        Reads the planner's usage records: the planner runs every chat turn on
        the model the user's composer sent (or their default), so its rows are
        the user's own model choices. Other scopes (judge, titles, artifact
        coders, ...) run on models the user never picked, and routed rows are
        the Auto router's pick, not the user's — both are excluded so the
        "Recent" list means "models I chose". One grouped query.
        """
        from sqlalchemy import func
        from app.models.llm_usage_record import LLMUsageRecord

        ids = [str(i) for i in (model_ids or [])]
        if not ids:
            return {}
        try:
            rows = (await db.execute(
                select(LLMUsageRecord.llm_model_id, func.max(LLMUsageRecord.created_at))
                .where(
                    LLMUsageRecord.organization_id == str(organization.id),
                    LLMUsageRecord.user_id == str(current_user.id),
                    LLMUsageRecord.scope == "planner",
                    LLMUsageRecord.routed == False,  # noqa: E712
                    LLMUsageRecord.llm_model_id.in_(ids),
                )
                .group_by(LLMUsageRecord.llm_model_id)
            )).all()
        except Exception:
            logger.exception("_last_used_at_by_model failed; model list unranked")
            return {}
        return {str(mid): last for mid, last in rows if last is not None}

    async def setup_default_providers(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User
    ):
        """Setup default LLM providers from config for a new organization"""
        for llm_config in settings.default_llm:
            provider = LLMProvider(
                name=llm_config["provider"],
                provider_type=llm_config["provider"],
                api_key=llm_config["key"],
                api_secret=llm_config.get("secret"),
                organization_id=organization.id,
                is_preset=True,
                use_preset_credentials=True
            )
            db.add(provider)
            
            for model_name in llm_config.get("available_models", []):
                model = LLMModel(
                    name=model_name,
                    model_id=model_name,
                    provider=provider,
                    is_preset=True
                )
                db.add(model)
        
        await db.commit()

    async def toggle_provider(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        provider_id: str,
        enabled: bool,
        *,
        as_manager: bool = False,
    ):
        """Enable/disable a provider.

        ``as_manager``: a provider manager (not an org LLM admin) may not turn
        off a provider that holds the org's default, small default or a group
        default — that would change which model other people start on."""
        provider = await db.execute(
            select(LLMProvider).filter(
                LLMProvider.id == provider_id,
                LLMProvider.organization_id == organization.id
            )
        )
        # unique(): LLMProvider.models is a joined eager load, and without it
        # SQLAlchemy refuses the result — every toggle used to 500.
        provider = provider.unique().scalar_one_or_none()

        if not provider:
            raise HTTPException(status_code=404, detail="Provider not found")

        if as_manager and not enabled:
            live = [m for m in (provider.models or []) if m.deleted_at is None]
            if any(m.is_default or m.is_small_default for m in live):
                raise AppError.forbidden(
                    ErrorCode.LLM_PROVIDER_HOLDS_DEFAULT,
                    "This provider holds the organization's default model. Ask an admin to change the default first.",
                )
            await self._ensure_not_group_default(db, organization, [str(m.id) for m in live])

        # Turning a provider back on makes its enabled models available again.
        # Like a model a manager turns on, those start restricted: a provider
        # manager never opens a model to the whole org.
        restricted_on_enable = []
        if as_manager and enabled and not provider.is_enabled:
            for m in provider.models or []:
                if m.deleted_at is None and m.is_enabled and not m.is_restricted:
                    m.is_restricted = True
                    restricted_on_enable.append(str(m.id))
        provider.is_enabled = enabled
        await db.commit()

        logger.info("LLM provider toggled: id=%s, name=%s, enabled=%s, org_id=%s", provider.id, provider.name, enabled, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_provider.toggled",
                user_id=str(current_user.id),
                resource_type="llm_provider",
                resource_id=str(provider.id),
                details={"name": provider.name, "enabled": enabled, "as_provider_manager": bool(as_manager),
                         "restricted_on_enable": restricted_on_enable},
            )
        except Exception:
            pass

        return {"success": True}

    async def toggle_model(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        enabled: bool,
        *,
        as_manager: bool = False,
    ):
        """Enable/disable a model.

        ``as_manager``: a model a provider manager turns on starts restricted,
        so turning it on never opens it to the whole org — an org LLM admin
        decides who may use it."""
        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()

        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        if enabled and (model.config or {}).get("training_agent_ids"):
            from app.models.model_training import ModelTrainingRun
            run = await db.get(ModelTrainingRun, model.id)
            if not run or run.deleted_at or run.status != "ready" or run.metrics.get("health") == "unavailable":
                raise HTTPException(409, "Deploy this model through Models first")
        if model.is_default or model.is_small_default:
            raise HTTPException(status_code=400, detail="Cannot disable models that are set as default or small default")
        if not enabled:
            await self._ensure_not_group_default(db, organization, [str(model.id)])

        if enabled and not model.is_enabled and model.model_kind == TRANSCRIPTION_KIND:
            # Turning voice on: prove the model answers first (Azure Speech is
            # not on every resource), so the switch never lies.
            from app.services import voice_transcription
            tested = await voice_transcription.test_model(model)
            if not tested["success"]:
                raise HTTPException(status_code=400, detail=tested["message"])

        restricted_now = False
        if as_manager and enabled and not model.is_enabled and not model.is_restricted:
            model.is_restricted = True
            restricted_now = True
        model.is_enabled = enabled
        await db.commit()

        logger.info("LLM model toggled: id=%s, name=%s, model_id=%s, enabled=%s, org_id=%s", model.id, model.name, model.model_id, enabled, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.toggled",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "model_id": model.model_id, "enabled": enabled,
                         "as_provider_manager": bool(as_manager), "restricted_on_enable": restricted_now},
            )
        except Exception:
            pass

        return {"success": True}

    async def toggle_vision(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        enabled: bool
    ):
        """Manually enable/disable image (vision) support for a model.

        Sets an explicit override so the choice survives catalog re-syncs, and
        updates the effective `supports_vision` flag that inference reads.
        """
        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()

        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        model.supports_vision_override = enabled
        model.supports_vision = enabled
        await db.commit()

        logger.info("LLM model vision toggled: id=%s, name=%s, model_id=%s, supports_vision=%s, org_id=%s", model.id, model.name, model.model_id, enabled, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.vision_toggled",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "model_id": model.model_id, "supports_vision": enabled},
            )
        except Exception:
            pass

        return {"success": True}

    async def toggle_image_generation(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        enabled: bool
    ):
        """Manually mark/unmark a model as an image-generation model.

        Sets an explicit override so the choice survives catalog re-syncs, and
        updates the effective `supports_image_generation` flag that gates the
        generate_image tool. An image model is never a chat default, so a model
        that is the default or small default cannot be marked — the admin picks
        another default first (mirrors toggle_model). Silently clearing the flag
        here used to leave the org with no default at all.
        """
        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()

        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        if enabled and (model.is_default or model.is_small_default):
            raise HTTPException(
                status_code=400,
                detail="Default and small default models cannot be marked as image-generation models. Set another default first.",
            )
        if enabled:
            await self._ensure_not_group_default(db, organization, [str(model.id)])

        model.supports_image_generation_override = enabled
        model.supports_image_generation = enabled
        await db.commit()

        logger.info("LLM model image-generation toggled: id=%s, name=%s, model_id=%s, supports_image_generation=%s, org_id=%s", model.id, model.name, model.model_id, enabled, organization.id)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.image_generation_toggled",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "model_id": model.model_id, "supports_image_generation": enabled},
            )
        except Exception:
            pass

        return {"success": True}

    async def set_temperature(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        temperature: float | None,
    ):
        """Set (or clear) a model's explicit sampling temperature.

        Stored on ``LLMModel.config['temperature']`` and merged so other config
        keys (e.g. routing_hint) are preserved. None clears the override — the
        client then sends no temperature parameter at all and the endpoint's own
        default applies, which is the only universally safe behavior (a growing
        set of models rejects any non-default temperature with a 400).
        """
        if temperature is not None and not (0.0 <= temperature <= 2.0):
            raise HTTPException(status_code=400, detail="Temperature must be between 0 and 2")

        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        _reject_decision_model(model, "a temperature")

        cfg = dict(model.config or {})
        if temperature is not None:
            cfg["temperature"] = temperature
        else:
            cfg.pop("temperature", None)
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        model.config = cfg
        await db.commit()

        logger.info(
            "LLM model temperature set: id=%s, model_id=%s, temperature=%s, org_id=%s",
            model.id, model.model_id, temperature, organization.id,
        )
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm_model.temperature_set", user_id=str(current_user.id),
                resource_type="llm_model", resource_id=str(model.id),
                details={"model_id": model.model_id, "temperature": temperature},
            )
        except Exception:
            pass

        return {"success": True, "temperature": temperature}

    async def set_max_images(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        limit: int | None,
    ):
        """Set (or clear) the most images the model accepts in one request.

        Stored on ``LLMModel.config['max_images_per_request']`` (merged, other
        keys kept). None removes the limit. Self-hosted endpoints such as vLLM
        reject requests over their ``--limit-mm-per-prompt``; the agent keeps
        the newest images within this limit (see app.ai.llm.image_limit).
        """
        if limit is not None and limit <= 0:
            raise HTTPException(status_code=400, detail="Max images per request must be a positive number")

        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        from app.ai.llm.image_limit import CONFIG_KEY
        cfg = dict(model.config or {})
        if limit is not None:
            cfg[CONFIG_KEY] = int(limit)
        else:
            cfg.pop(CONFIG_KEY, None)
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        model.config = cfg
        await db.commit()

        logger.info(
            "LLM model max images set: id=%s, model_id=%s, max_images_per_request=%s, org_id=%s",
            model.id, model.model_id, limit, organization.id,
        )
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm_model.max_images_set", user_id=str(current_user.id),
                resource_type="llm_model", resource_id=str(model.id),
                details={"model_id": model.model_id, "max_images_per_request": limit},
            )
        except Exception:
            pass

        return {"success": True, "max_images_per_request": limit}

    async def _org_model(self, db: AsyncSession, organization: Organization, model_id: str):
        model = (await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        return model

    async def set_context_profile(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        profile: str,
    ):
        """Set (or reset to auto) the model's context profile.

        Stored on ``LLMModel.config['context_profile']`` (merged, other keys
        kept); ``auto`` removes the key so the organization's setting applies.
        See app.ai.context_profiles.
        """
        from app.ai import context_profiles as cp
        choice = cp.normalize_choice(profile)
        if choice is None:
            raise HTTPException(status_code=400, detail="Context profile must be auto, slim, compact or regular")
        model = await self._org_model(db, organization, model_id)
        cfg = dict(model.config or {})
        if choice == cp.AUTO:
            cfg.pop(cp.MODEL_CONFIG_KEY, None)
        else:
            cfg[cp.MODEL_CONFIG_KEY] = choice
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        model.config = cfg
        await db.commit()

        logger.info(
            "LLM model context profile set: id=%s, model_id=%s, context_profile=%s, org_id=%s",
            model.id, model.model_id, choice, organization.id,
        )
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm_model.context_profile_set", user_id=str(current_user.id),
                resource_type="llm_model", resource_id=str(model.id),
                details={"model_id": model.model_id, "context_profile": choice},
            )
        except Exception:
            pass
        return {"success": True, **(await self.get_context_profile(db, organization, model_id))}

    async def get_context_profile(self, db: AsyncSession, organization: Organization, model_id: str):
        """The model's setting and the profile it resolves to: its own, the
        organization's, or picked by its context window."""
        from app.services.context_profile_service import model_resolution
        model = await self._org_model(db, organization, model_id)
        settings = await organization.get_settings(db)
        return model_resolution(model, settings)

    async def set_context_window(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        tokens: int | None
    ):
        """Manually size (or reset) a model's context window.

        A value sets an explicit override so the choice survives catalog
        re-syncs, and updates the effective `context_window_tokens` the agent's
        token budget reads. None clears the override: preset models fall back
        to the catalog size, custom models to whatever was set at creation.
        """
        if tokens is not None and tokens <= 0:
            raise HTTPException(status_code=400, detail="Context window must be a positive number of tokens")
        # Column is a 32-bit INTEGER; anything larger is a client error, not a DB crash.
        if tokens is not None and tokens > MAX_CONTEXT_WINDOW_TOKENS:
            raise HTTPException(status_code=400, detail="Context window is too large")

        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()

        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        model.context_window_tokens_override = tokens
        if tokens is not None:
            model.context_window_tokens = tokens
        else:
            # Reset: preset models return to the catalog size; custom models keep
            # their stored value (there is no catalog to fall back to).
            catalog = next(
                (
                    m for m in LLM_MODEL_DETAILS
                    if m["model_id"] == model.model_id
                    and m["provider_type"] == model.provider.provider_type
                ),
                None
            )
            if catalog and catalog.get("context_window_tokens") is not None:
                model.context_window_tokens = catalog["context_window_tokens"]
            elif model.is_custom and model.context_window_tokens is None:
                # Clearing the override on a custom model must not reintroduce
                # a NULL window — fall back to the same default used at creation.
                model.context_window_tokens = DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW
        await db.commit()

        logger.info("LLM model context window set: id=%s, name=%s, model_id=%s, context_window_tokens=%s, override=%s, org_id=%s", model.id, model.name, model.model_id, model.context_window_tokens, tokens, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.context_window_set",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "model_id": model.model_id, "context_window_tokens": model.context_window_tokens, "override": tokens},
            )
        except Exception:
            pass

        return {"success": True, "context_window_tokens": model.context_window_tokens}

    async def set_pricing(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        input_cost: float | None,
        output_cost: float | None,
        input_set: bool = True,
        output_set: bool = True,
    ):
        """Set (or clear) a model's per-million-token USD pricing (input/output).

        Powers the cost console and the Auto-router savings math. A negative
        value is rejected. Applies to any model the org owns (preset or custom)
        — an admin often needs to correct a preset rate or price a self-hosted
        model the catalog can't.

        ``input_set`` / ``output_set`` mirror whether the request actually
        carried that field, so the two sentinels stay distinct: an *omitted*
        field is left unchanged, while a field sent *explicitly as null* clears
        the admin override and reverts the resolved value to the catalog price
        (``None`` for a custom model with no catalog entry). Without this
        distinction there was no way to undo a price once set — the clear and
        the "don't touch" both arrived as ``None``.
        """
        for label, val in (("input", input_cost), ("output", output_cost)):
            if val is not None and val < 0:
                raise HTTPException(status_code=400, detail=f"{label} cost must be non-negative")

        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")

        # Catalog row for this model (if any) — the price a cleared override
        # falls back to, exactly as set_context_window resets the window.
        catalog = next(
            (
                m for m in LLM_MODEL_DETAILS
                if m["model_id"] == model.model_id
                and m["provider_type"] == model.provider.provider_type
            ),
            None,
        )

        # For each field present in the request: a value is stored as an
        # override (so catalog re-syncs never revert it) and as the resolved
        # value everything else reads; an explicit null clears the override and
        # reverts to the catalog price.
        if input_set:
            if input_cost is not None:
                model.input_cost_per_million_tokens_usd_override = float(input_cost)
                model.input_cost_per_million_tokens_usd = float(input_cost)
            else:
                model.input_cost_per_million_tokens_usd_override = None
                model.input_cost_per_million_tokens_usd = (
                    catalog.get("input_cost_per_million_tokens_usd") if catalog else None
                )
        if output_set:
            if output_cost is not None:
                model.output_cost_per_million_tokens_usd_override = float(output_cost)
                model.output_cost_per_million_tokens_usd = float(output_cost)
            else:
                model.output_cost_per_million_tokens_usd_override = None
                model.output_cost_per_million_tokens_usd = (
                    catalog.get("output_cost_per_million_tokens_usd") if catalog else None
                )
        await db.commit()

        logger.info(
            "LLM model pricing set: id=%s, model_id=%s, in=%s, out=%s, org_id=%s",
            model.id, model.model_id,
            model.input_cost_per_million_tokens_usd,
            model.output_cost_per_million_tokens_usd, organization.id,
        )
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm_model.pricing_set", user_id=str(current_user.id),
                resource_type="llm_model", resource_id=str(model.id),
                details={
                    "model_id": model.model_id,
                    "input_cost_per_million_tokens_usd": model.input_cost_per_million_tokens_usd,
                    "output_cost_per_million_tokens_usd": model.output_cost_per_million_tokens_usd,
                },
            )
        except Exception:
            pass

        return {
            "success": True,
            "input_cost_per_million_tokens_usd": model.input_cost_per_million_tokens_usd,
            "output_cost_per_million_tokens_usd": model.output_cost_per_million_tokens_usd,
        }

    async def set_reasoning(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        update: "ModelReasoningUpdate",
    ):
        """Set a model's reasoning settings (``LLMModel.config``).

        Only the fields present in the request change: ``mode`` →
        ``reasoning_mode``, ``like_model_id`` → ``reasoning_model_id``,
        ``default_effort`` → ``reasoning_effort`` (the model's default level),
        ``params`` → ``reasoning_params`` (raw request fields per level).
        Other config keys (temperature, routing_hint) are preserved.
        """
        from app.ai.llm.reasoning import reasoning_info

        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        _reject_decision_model(model, "reasoning settings")
        provider_type = model.provider.provider_type

        cfg = dict(model.config or {})
        fields = update.model_fields_set
        if "mode" in fields:
            if update.mode is None or update.mode == "auto":
                cfg.pop("reasoning_mode", None)
                cfg.pop("reasoning_model_id", None)
            else:
                cfg["reasoning_mode"] = update.mode
                if update.mode != "like":
                    cfg.pop("reasoning_model_id", None)
        if "like_model_id" in fields:
            if update.like_model_id:
                cfg["reasoning_model_id"] = update.like_model_id
            else:
                cfg.pop("reasoning_model_id", None)
        if cfg.get("reasoning_mode") == "like" and not cfg.get("reasoning_model_id"):
            raise HTTPException(status_code=400, detail="Choose the model this one behaves like")
        if "default_effort" in fields:
            if update.default_effort:
                cfg["reasoning_effort"] = update.default_effort
            else:
                cfg.pop("reasoning_effort", None)
        if "params" in fields:
            if update.params:
                cfg["reasoning_params"] = update.params
            else:
                cfg.pop("reasoning_params", None)
        if cfg.get("reasoning_mode") == "custom" and not cfg.get("reasoning_params"):
            raise HTTPException(status_code=400, detail="Custom mode needs raw request fields for at least one level")
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        model.config = cfg
        await db.commit()

        logger.info(
            "LLM model reasoning set: id=%s, model_id=%s, mode=%s, default=%s, levels_with_params=%s, org_id=%s",
            model.id, model.model_id, cfg.get("reasoning_mode", "auto"), cfg.get("reasoning_effort"),
            sorted((cfg.get("reasoning_params") or {}).keys()), organization.id,
        )
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.reasoning_updated",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={
                    "name": model.name, "model_id": model.model_id,
                    "mode": cfg.get("reasoning_mode", "auto"),
                    "like_model_id": cfg.get("reasoning_model_id"),
                    "default_effort": cfg.get("reasoning_effort"),
                    "levels_with_params": sorted((cfg.get("reasoning_params") or {}).keys()),
                },
            )
        except Exception:
            pass
        return {"success": True, "reasoning": reasoning_info(model.model_id, cfg, provider_type)}

    async def test_reasoning(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        effort: str,
    ):
        """Run one agent-shaped request at ``effort`` against the saved model
        (its current reasoning settings included) and report what came back."""
        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at == None,
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        _reject_decision_model(model, "reasoning settings")
        llm = LLM(model, usage_session_maker=async_session_maker)
        return await llm.test_agent_call(effort)

    async def _get_decision_model(self, db: AsyncSession, organization: Organization, model_id: str) -> LLMModel:
        model = (await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at == None,  # noqa: E711
            )
        )).unique().scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        if getattr(model, "model_kind", "chat") != "decision":
            raise HTTPException(status_code=400, detail="Decision settings apply only to decision models.")
        return model

    async def update_decision_settings(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        update: dict,
    ) -> LLMModel:
        """Set a decision model's wire settings (``LLMModel.config``): format,
        path, wire model id, question limits, timeout, keep_alive, caching.
        Only keys present change; a null value resets to the catalog default."""
        from app.ai.llm.decisions import validate_settings
        model = await self._get_decision_model(db, organization, model_id)
        try:
            cleaned = validate_settings(update)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        cfg = dict(model.config or {})
        for key, val in cleaned.items():
            if val is None:
                cfg.pop(key, None)
            else:
                cfg[key] = val
        model.config = cfg or None
        db.add(model)
        await db.commit()
        await db.refresh(model)
        logger.info("LLM decision settings set: id=%s, keys=%s, org_id=%s", model.id, sorted(cleaned), organization.id)
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.decision_settings_set",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(model.id),
                details={"name": model.name, "model_id": model.model_id, "settings": cleaned},
            )
        except Exception:
            pass
        return model

    async def test_decision(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
    ) -> dict:
        """Ask the decision model one yes/no question; report the probability
        and latency. Not recorded as usage (an admin connectivity check)."""
        from app.ai.llm.decisions import DecisionError
        model = await self._get_decision_model(db, organization, model_id)
        llm = LLM(model, usage_session_maker=async_session_maker)
        try:
            result = await llm.decide(
                "The customer wrote: 'My card was charged twice and I want a refund.'",
                [{"type": "predicate", "name": "refund_request",
                  "instructions": "Is the customer asking for a refund?"}],
                usage_scope="decision.test", should_record=False,
            )
        except DecisionError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        answer = result.by_name().get("refund_request") or {}
        if answer.get("type") == "refusal":
            raise HTTPException(status_code=502, detail="The decision model declined the test question.")
        return {
            "ok": True,
            "probability": answer.get("probability"),
            "latency_ms": result.latency_ms,
            "input_tokens": result.input_tokens,
            "model": result.model,
        }

    async def set_routing_hint(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_id: str,
        hint: str | None,
    ):
        """Set (or clear) a model's Auto-router guidance.

        Stored on ``LLMModel.config['routing_hint']`` and merged so other config
        keys (e.g. reasoning_effort) are preserved. A non-empty hint makes the
        model a routing target the planner can escalate to; clearing it removes
        the model from the routing set. Empty/whitespace clears.
        """
        model = await db.execute(
            select(LLMModel).join(LLMProvider).filter(
                LLMModel.id == model_id,
                LLMProvider.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        model = model.scalar_one_or_none()
        if not model:
            raise HTTPException(status_code=404, detail="Model not found")
        _reject_decision_model(model, "routing guidance")

        cfg = dict(model.config or {})
        clean = (hint or "").strip()
        if clean:
            if len(clean) > 500:
                clean = clean[:500]
            cfg["routing_hint"] = clean
        else:
            cfg.pop("routing_hint", None)
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        model.config = cfg
        await db.commit()

        logger.info(
            "LLM model routing hint set: id=%s, model_id=%s, has_hint=%s, org_id=%s",
            model.id, model.model_id, bool(clean), organization.id,
        )
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm_model.routing_hint_set", user_id=str(current_user.id),
                resource_type="llm_model", resource_id=str(model.id),
                details={"model_id": model.model_id, "has_hint": bool(clean)},
            )
        except Exception:
            pass

        return {"success": True, "routing_hint": cfg.get("routing_hint")}

    async def get_fallback_order(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ):
        """The org's LLM fallback state: toggle value + ordered model summaries.

        Only models a run could fall back to are listed: a deleted or disabled
        model (or one whose provider is) has no row left in the UI to take it
        out of the order.
        """
        settings = await organization.get_settings(db)
        from app.ai.llm.fallback import get_fallback_order as _read_order
        order = _read_order(settings)
        enabled = bool(getattr(settings.get_config("llm_fallback"), "value", False))

        models = []
        if order:
            result = await db.execute(
                select(LLMModel).join(LLMProvider).filter(
                    LLMModel.id.in_(order),
                    LLMModel.organization_id == organization.id,
                    *_LIVE_MODEL,
                )
            )
            by_id = {str(m.id): m for m in result.unique().scalars().all()}
            for mid in order:
                m = by_id.get(mid)
                if not m:
                    continue
                models.append({
                    "id": str(m.id),
                    "name": m.name,
                    "model_id": m.model_id,
                    "provider_type": getattr(m.provider, "provider_type", None),
                    "provider_name": getattr(m.provider, "name", None),
                    "is_active": True,
                })
        return {"enabled": enabled, "order": models}

    async def set_fallback_order(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        model_ids: list[str],
    ):
        """Persist the org's ordered LLM fallback list (settings key
        ``llm_fallback_order``). Validates every id against the org's models;
        dedupes preserving order; drops the ones deleted or disabled since the
        client loaded the list; caps the length."""
        from app.ai.llm.fallback import MAX_FALLBACK_CHAIN

        seen: set[str] = set()
        ids: list[str] = []
        for raw in model_ids or []:
            mid = str(raw).strip()
            if mid and mid not in seen:
                seen.add(mid)
                ids.append(mid)
        if len(ids) > MAX_FALLBACK_CHAIN:
            raise HTTPException(status_code=400, detail=f"Fallback order is capped at {MAX_FALLBACK_CHAIN} models.")

        if ids:
            result = await db.execute(
                select(LLMModel.id, and_(*_LIVE_MODEL)).join(LLMProvider).filter(
                    LLMModel.id.in_(ids),
                    LLMModel.organization_id == organization.id,
                )
            )
            known = {str(mid): bool(live) for mid, live in result.all()}
            missing = [i for i in ids if i not in known]
            if missing:
                raise HTTPException(status_code=400, detail=f"Unknown model id(s) in fallback order: {', '.join(missing)}")
            ids = [i for i in ids if known[i]]
            image_ids = (await db.execute(
                select(LLMModel.id).filter(LLMModel.id.in_(ids), LLMModel.supports_image_generation == True)  # noqa: E712
            )).scalars().all()
            if image_ids:
                raise HTTPException(status_code=400, detail="Image-generation models cannot be in the fallback order.")
            decision_ids = (await db.execute(
                select(LLMModel.id).filter(LLMModel.id.in_(ids), LLMModel.model_kind == "decision")
            )).scalars().all()
            if decision_ids:
                raise HTTPException(status_code=400, detail="Decision models cannot be in the fallback order.")
            transcription_ids = (await db.execute(
                select(LLMModel.id).filter(LLMModel.id.in_(ids), LLMModel.model_kind == TRANSCRIPTION_KIND)
            )).scalars().all()
            if transcription_ids:
                raise HTTPException(status_code=400, detail="Transcription models cannot be in the fallback order.")

        settings = await organization.get_settings(db)
        cfg = dict(settings.config or {})
        cfg["llm_fallback_order"] = ids
        settings.config = cfg  # reassign so SQLAlchemy detects the JSON change
        db.add(settings)
        await db.commit()

        logger.info("LLM fallback order set: org_id=%s, count=%d", organization.id, len(ids))
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="llm.fallback_order_set", user_id=str(current_user.id),
                resource_type="organization_settings", resource_id=str(organization.id),
                details={"model_ids": ids},
            )
        except Exception:
            pass

        return await self.get_fallback_order(db, organization, current_user)

    async def _create_models(
        self,
        db: AsyncSession,
        organization: Organization,
        provider: LLMProvider,
        current_user: User,
        models: list[dict]
    ):
        # First check if org already has a default model
        existing_default = await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.is_default == True)
        )
        # .first() (not scalar_one_or_none) so an org that already has more than
        # one default model doesn't blow up here — we only need to know one exists.
        has_default_model = existing_default.scalars().first() is not None
        # And whether org already has a small default model
        existing_small_default = await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(getattr(LLMModel, "is_small_default") == True)
        )
        # Same here: tolerate multiple small-default rows instead of raising.
        has_small_default_model = existing_small_default.scalars().first() is not None

        def _catalog_details(model: dict) -> dict | None:
            return _catalog_model(provider.provider_type, model["model_id"])

        def _incoming_model_is_enabled(model: dict, model_details: dict | None) -> bool:
            if provider.is_preset and model_details and not model.get("is_custom", False):
                return model_details.get("is_enabled", True)
            return model.get("is_enabled", True)

        for model in models:
            _prepare_model_kind(provider.provider_type, model)

        desired_default_model_id = None
        desired_small_default_model_id = None
        for model in models:
            model_details = _catalog_details(model)
            if not model_details or not _incoming_model_is_enabled(model, model_details):
                continue
            if (
                desired_default_model_id is None
                and not has_default_model
                and model_details.get("is_default", False)
            ):
                desired_default_model_id = model["model_id"]
            if (
                desired_small_default_model_id is None
                and not has_small_default_model
                and model_details.get("is_small_default", False)
            ):
                desired_small_default_model_id = model["model_id"]

        for model in models:
            # For preset models: remove context_window_tokens and pricing from model dict (we only use preset values)
            # For custom models: allow these fields to be set by clients
            is_preset_model = model.get("is_preset", False) or not model.get("is_custom", False)
            if is_preset_model:
                model_dict = {
                    k: v for k, v in model.items() 
                    if k not in ["context_window_tokens", "input_cost_per_million_tokens_usd", "output_cost_per_million_tokens_usd"]
                }
            else:
                model_dict = model
            db_model = LLMModel(**model_dict)
            db_model.organization_id = organization.id
            db_model.provider = provider
            db_model.is_custom = model.get("is_custom", False)
            # A custom model's name is whatever the admin typed in the provider
            # dialog. Blank (or a client that omits it entirely) falls back to
            # the model_id — `name` is NOT NULL, so without this an API caller
            # that sends only a model_id gets an IntegrityError. The catalog
            # branch below can still upgrade a *nameless* custom model to the
            # catalog's nicer label; an explicit name always wins.
            if db_model.is_custom:
                db_model.name = (model.get("name") or "").strip() or model["model_id"]

            # Check if this model would be default according to config
            model_details = _catalog_details(model)

            if provider.is_preset and model_details and not db_model.is_custom:
                db_model.is_enabled = model_details.get("is_enabled", True)
            else:
                db_model.is_enabled = model.get("is_enabled", True)

            # Image-generation models are NOT chat models — never (auto-)assign
            # them as the org's default or small default.
            is_image_gen = bool(
                (model_details or {}).get("supports_image_generation")
                or model.get("supports_image_generation")
            )
            # Decision and transcription models are not chat models either.
            is_decision = (
                (model_details or {}).get("model_kind") in GENERAL_CHAT_EXCLUDED_KINDS
                or model.get("model_kind") in GENERAL_CHAT_EXCLUDED_KINDS
            )
            if (model_details or {}).get("model_kind") in NON_CHAT_MODEL_KINDS:
                db_model.model_kind = model_details["model_kind"]

            # Only set as default if there's no existing default and this model should be default
            if is_image_gen or is_decision:
                db_model.is_default = False
            elif desired_default_model_id and model["model_id"] == desired_default_model_id and not has_default_model:
                db_model.is_default = True
                # Only allow one default model
                has_default_model = True
            # Fallback: if org still has no default and this is an enabled model, make it the default
            # This ensures custom/Azure providers (not in LLM_MODEL_DETAILS) get a default model
            elif not desired_default_model_id and not has_default_model and db_model.is_enabled:
                db_model.is_default = True
                has_default_model = True
            else:
                db_model.is_default = False

            # Only set as small default if there's no existing small default and this model should be small default
            if is_image_gen or is_decision:
                setattr(db_model, "is_small_default", False)
            elif desired_small_default_model_id and model["model_id"] == desired_small_default_model_id and not has_small_default_model:
                setattr(db_model, "is_small_default", True)
                has_small_default_model = True
            # Fallback: if org still has no small default and this is an enabled model, make it the small default
            elif not desired_small_default_model_id and not has_small_default_model and db_model.is_enabled:
                setattr(db_model, "is_small_default", True)
                has_small_default_model = True
            else:
                setattr(db_model, "is_small_default", False)
            
            # Set context_window_tokens, pricing, and supports_vision
            # For preset models: use values from LLM_MODEL_DETAILS
            # For custom models: use values from model dict if provided (already set via LLMModel(**model_dict))
            # A non-null supports_vision_override always wins over the catalog default (see _resolve_supports_vision).
            vision_override = model.get("supports_vision_override")
            db_model.supports_vision_override = vision_override
            cw_override = model.get("context_window_tokens_override")
            db_model.context_window_tokens_override = cw_override
            if model_details and not db_model.is_custom:
                if model_details.get("context_window_tokens") is not None:
                    db_model.context_window_tokens = model_details["context_window_tokens"]
                if model_details.get("max_output_tokens") is not None:
                    db_model.max_output_tokens = model_details["max_output_tokens"]
                if model_details.get("input_cost_per_million_tokens_usd") is not None:
                    db_model.input_cost_per_million_tokens_usd = self._resolve_cost(
                        db_model.input_cost_per_million_tokens_usd_override,
                        model_details["input_cost_per_million_tokens_usd"],
                    )
                if model_details.get("output_cost_per_million_tokens_usd") is not None:
                    db_model.output_cost_per_million_tokens_usd = self._resolve_cost(
                        db_model.output_cost_per_million_tokens_usd_override,
                        model_details["output_cost_per_million_tokens_usd"],
                    )
                db_model.supports_vision = self._resolve_supports_vision(
                    vision_override, model_details.get("supports_vision", False)
                )
                img_override = model.get("supports_image_generation_override")
                db_model.supports_image_generation_override = img_override
                db_model.supports_image_generation = self._resolve_supports_vision(
                    img_override, model_details.get("supports_image_generation", False)
                )
            elif db_model.is_custom:
                # Inherit catalog fields when model_id+provider_type match; user values take precedence.
                if model_details:
                    if not model.get("name"):
                        db_model.name = model_details["name"]
                    if db_model.context_window_tokens is None and model_details.get("context_window_tokens") is not None:
                        db_model.context_window_tokens = model_details["context_window_tokens"]
                    if db_model.max_output_tokens is None and model_details.get("max_output_tokens") is not None:
                        db_model.max_output_tokens = model_details["max_output_tokens"]
                    if db_model.input_cost_per_million_tokens_usd is None and model_details.get("input_cost_per_million_tokens_usd") is not None:
                        db_model.input_cost_per_million_tokens_usd = model_details["input_cost_per_million_tokens_usd"]
                    if db_model.output_cost_per_million_tokens_usd is None and model_details.get("output_cost_per_million_tokens_usd") is not None:
                        db_model.output_cost_per_million_tokens_usd = model_details["output_cost_per_million_tokens_usd"]
                    base_vision = bool(model.get("supports_vision")) or model_details.get("supports_vision", False)
                    db_model.supports_vision = self._resolve_supports_vision(vision_override, base_vision)
                    img_override = model.get("supports_image_generation_override")
                    db_model.supports_image_generation_override = img_override
                    base_image = bool(model.get("supports_image_generation")) or model_details.get("supports_image_generation", False)
                    db_model.supports_image_generation = self._resolve_supports_vision(img_override, base_image)
                else:
                    db_model.supports_vision = self._resolve_supports_vision(
                        vision_override, model.get("supports_vision", False)
                    )
            else:
                db_model.supports_vision = self._resolve_supports_vision(
                    vision_override, db_model.supports_vision
                )

            # Last resort: a model the catalog has never heard of (a Bedrock
            # inference profile, a gateway alias, a brand-new deployment) gets
            # no rate from LLM_MODEL_DETAILS, and the branches above only read
            # the catalog. Without this its every call records total_cost_usd=0
            # — an entire provider's spend silently missing from the cost
            # console rather than merely approximate. The admin typed a rate
            # into the request; honor it.
            for _field in ("input_cost_per_million_tokens_usd", "output_cost_per_million_tokens_usd"):
                if getattr(db_model, _field, None) is None:
                    _supplied = model.get(_field)
                    if _supplied is not None:
                        try:
                            setattr(db_model, _field, float(_supplied))
                        except (TypeError, ValueError):
                            logger.warning(
                                "ignoring non-numeric %s=%r for model %s",
                                _field, _supplied, model.get("model_id"),
                            )

            # A non-null context-window override always wins over catalog/user values.
            if cw_override is not None:
                db_model.context_window_tokens = int(cw_override)
            # Custom model, no catalog match, no user/admin size: assume a
            # conservative default rather than leaving the window NULL (which
            # silently degrades every window-derived budget downstream).
            if db_model.is_custom and db_model.context_window_tokens is None:
                db_model.context_window_tokens = DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW

            db.add(db_model)

        await db.commit()

    @staticmethod
    def _missing_secrets_for_auth_mode(provider: LLMProvider) -> list:
        """The secret slots this provider's active auth mode needs but doesn't
        have (mirrors how app.ai.llm.LLM reads them): Azure api_key → key,
        Entra client secret → the secret slot, Entra default → none; Bedrock
        api_key → key, access_keys → both, IAM → none; Vertex service account
        → key, ADC → none; custom (OpenAI-compatible) → none (keyless local
        endpoints are valid); every other provider → key."""
        cfg = provider.additional_config if isinstance(provider.additional_config, dict) else {}
        ptype = provider.provider_type
        if ptype == "azure":
            mode = cfg.get("auth_mode") or "api_key"
            need = {"api_key": ["api_key"], "entra_client_secret": ["api_secret"]}.get(mode, [])
        elif ptype == "bedrock":
            mode = cfg.get("auth_mode") or "iam"
            need = {"api_key": ["api_key"], "access_keys": ["api_key", "api_secret"]}.get(mode, [])
        elif ptype == "vertex":
            need = ["api_key"] if (cfg.get("auth_mode") or "adc") == "service_account" else []
        elif is_openai_compatible(ptype):
            need = []
        else:
            need = ["api_key"]
        try:
            key, secret = provider.decrypt_credentials()
        except Exception:
            key, secret = None, None
        have = {"api_key": bool(key), "api_secret": bool(secret)}
        return [slot for slot in need if not have[slot]]

    def _set_provider_credentials(
        self, 
        provider: LLMProvider,
        credentials: dict
    ):
        api_key = credentials.get("api_key") or None
        api_secret = credentials.get("api_secret") or None

        # Merge/maintain provider-specific additional_config
        # Always work on a COPY so SQLAlchemy sees a new object assignment for JSON column
        existing_additional_config = dict(provider.additional_config or {})

        # Azure: endpoint_url
        if provider.provider_type == "azure":
            # Only act on endpoint_url if the key is present in the payload
            if "endpoint_url" in credentials:
                endpoint_url = credentials.get("endpoint_url")
                if endpoint_url:
                    existing_additional_config = { **existing_additional_config, "endpoint_url": endpoint_url }
                elif credentials.get("endpoint_url") is None or credentials.get("endpoint_url") == "":
                    # Explicitly clear endpoint_url when set to empty/null
                    existing_additional_config.pop("endpoint_url", None)

            # Entra ID auth: auth_mode + service-principal identifiers are
            # non-secret → additional_config; the client_secret is a secret and
            # rides the encrypted api_secret slot (api_key keeps the API key so
            # switching modes doesn't lose either credential).
            if "auth_mode" in credentials:
                raw_auth_mode = credentials.get("auth_mode")
                auth_mode = raw_auth_mode.lower() if isinstance(raw_auth_mode, str) else raw_auth_mode
                allowed_auth_modes = {"api_key", "entra_client_secret", "entra_default"}
                if auth_mode not in allowed_auth_modes:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid auth_mode for Azure provider: {raw_auth_mode!r}. "
                               f"Allowed values are: {', '.join(sorted(allowed_auth_modes))}."
                    )
                existing_additional_config = { **existing_additional_config, "auth_mode": auth_mode }
            for entra_field in ("tenant_id", "client_id"):
                if entra_field in credentials:
                    value = credentials.get(entra_field)
                    if value:
                        existing_additional_config = { **existing_additional_config, entra_field: value }
                    else:
                        existing_additional_config.pop(entra_field, None)
            if credentials.get("client_secret"):
                api_secret = credentials["client_secret"]

        # OpenAI: base_url (optional)
        if provider.provider_type == "openai":
            base_url = credentials.get("base_url")
            if base_url:
                _check_provider_url(base_url)
                existing_additional_config = { **existing_additional_config, "base_url": base_url }
            elif "base_url" in credentials and (credentials.get("base_url") is None or credentials.get("base_url") == ""):
                # Explicitly clear base_url
                existing_additional_config.pop("base_url", None)

        # OpenAI / Azure: native web search opt-in (non-secret flag → additional_config)
        if provider.provider_type in ("openai", "azure"):
            if "enable_web_search" in credentials:
                existing_additional_config = {
                    **existing_additional_config,
                    "enable_web_search": bool(credentials.get("enable_web_search")),
                }

        # Azure / Custom: opt-in to the Responses API (off → Chat Completions).
        # Azure: gates web search. Custom: for OpenAI-compatible servers whose
        # Chat Completions path drops tool calls (e.g. gpt-oss on vLLM/NIM
        # without a tool-call parser) but whose /v1/responses parses them.
        if provider.provider_type == "azure" or is_openai_compatible(provider.provider_type):
            if "use_responses_api" in credentials:
                existing_additional_config = {
                    **existing_additional_config,
                    "use_responses_api": bool(credentials.get("use_responses_api")),
                }

        # Custom (OpenAI-compatible): base_url (required), verify_ssl (optional)
        if is_openai_compatible(provider.provider_type):
            base_url = credentials.get("base_url")
            if base_url:
                _check_provider_url(base_url)
                existing_additional_config = { **existing_additional_config, "base_url": base_url }
            # For custom providers, base_url is required - don't clear it
            if "verify_ssl" in credentials:
                raw_verify_ssl = credentials.get("verify_ssl", True)
                # Coerce string values to boolean (frontend may send "true"/"false" strings)
                if isinstance(raw_verify_ssl, str):
                    verify_ssl = raw_verify_ssl.lower() not in ("false", "0", "no", "")
                else:
                    verify_ssl = bool(raw_verify_ssl)
                existing_additional_config = { **existing_additional_config, "verify_ssl": verify_ssl }
            if credentials.get("prompt_cache_markers") is not None:
                raw_markers = credentials["prompt_cache_markers"]
                markers = raw_markers.lower() not in ("false", "0", "no", "") if isinstance(raw_markers, str) else bool(raw_markers)
                existing_additional_config = { **existing_additional_config, "prompt_cache_markers": markers }

        # Bedrock: region (required), auth_mode
        if provider.provider_type == "bedrock":
            region = credentials.get("region")
            if region:
                existing_additional_config = { **existing_additional_config, "region": region }
            # Only update auth_mode when explicitly present in the payload
            if "auth_mode" in credentials:
                raw_auth_mode = credentials.get("auth_mode")
                # Normalize to lowercase string if provided as a string
                if isinstance(raw_auth_mode, str):
                    auth_mode = raw_auth_mode.lower()
                else:
                    auth_mode = raw_auth_mode

                allowed_auth_modes = {"iam", "api_key", "access_keys"}
                if auth_mode not in allowed_auth_modes:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid auth_mode for Bedrock provider: {raw_auth_mode!r}. "
                               f"Allowed values are: {', '.join(sorted(allowed_auth_modes))}."
                    )

                existing_additional_config = { **existing_additional_config, "auth_mode": auth_mode }

            # Assume role: non-secret settings → additional_config. Present
            # keys replace the stored value; empty clears it.
            from app.core.aws_session import EXTERNAL_ID_RE, ROLE_ARN_RE, ROLE_SESSION_NAME_RE
            for field, pattern, label in (
                ("role_arn", ROLE_ARN_RE, "Role ARN must look like arn:aws:iam::123456789012:role/name"),
                ("external_id", EXTERNAL_ID_RE, "External ID must be 2-1224 characters: letters, digits and +=,.@:/-"),
                ("role_session_name", ROLE_SESSION_NAME_RE, "Role session name must be 2-64 characters: letters, digits and +=,.@-"),
            ):
                if field not in credentials:
                    continue
                raw = credentials.get(field)
                value = raw.strip() if isinstance(raw, str) else raw
                if value:
                    if not isinstance(value, str) or not pattern.match(value):
                        raise HTTPException(status_code=400, detail=label)
                    existing_additional_config = { **existing_additional_config, field: value }
                else:
                    existing_additional_config.pop(field, None)

            # Map AWS access keys to api_key/api_secret for encrypted storage
            if credentials.get("aws_access_key_id"):
                api_key = credentials["aws_access_key_id"]
            if credentials.get("aws_secret_access_key"):
                api_secret = credentials["aws_secret_access_key"]
            # A session token belongs to one temporary key pair: a new token
            # replaces the stored one, and a new key ID or secret without a
            # token clears it. It means nothing outside access_keys auth, so
            # leaving that mode clears it too.
            session_token = (credentials.get("aws_session_token") or "").strip() or None
            new_keys = bool(credentials.get("aws_access_key_id") or credentials.get("aws_secret_access_key"))
            left_access_keys = existing_additional_config.get("auth_mode", "iam") != "access_keys"
            if session_token or new_keys or left_access_keys:
                extra = provider.decrypt_extra_secrets() if provider.extra_secrets else {}
                token = None if left_access_keys else session_token
                if extra.get("aws_session_token") != token:
                    # Unchanged → leave the ciphertext alone, so re-saving the
                    # form doesn't read as a credential change in the audit log.
                    provider.encrypt_extra_secrets({**extra, "aws_session_token": token})

            # The role's settings only mean something with a role, and api_key
            # auth never assumes one: drop what's left over.
            if existing_additional_config.get("auth_mode") == "api_key":
                for field in ("role_arn", "external_id", "role_session_name"):
                    existing_additional_config.pop(field, None)
            elif not existing_additional_config.get("role_arn"):
                existing_additional_config.pop("external_id", None)
                existing_additional_config.pop("role_session_name", None)

        # Vertex: project_id + location + auth_mode are non-secret →
        # additional_config; the service account key JSON is a secret and rides
        # the encrypted api_key slot.
        if provider.provider_type == "vertex":
            if "project_id" in credentials:
                project_id = credentials.get("project_id")
                if project_id:
                    existing_additional_config = { **existing_additional_config, "project_id": project_id }
                else:
                    existing_additional_config.pop("project_id", None)
            if "location" in credentials:
                raw_location = credentials.get("location")
                location = raw_location.strip().lower() if isinstance(raw_location, str) else raw_location
                if location:
                    existing_additional_config = { **existing_additional_config, "location": location }
                else:
                    # Blank means "use the default" rather than "no location":
                    # global is where the newer Gemini models and every
                    # third-party publisher model are served.
                    existing_additional_config.pop("location", None)
            if "auth_mode" in credentials:
                raw_auth_mode = credentials.get("auth_mode")
                auth_mode = raw_auth_mode.lower() if isinstance(raw_auth_mode, str) else raw_auth_mode
                allowed_auth_modes = {"adc", "service_account"}
                if auth_mode not in allowed_auth_modes:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid auth_mode for Vertex provider: {raw_auth_mode!r}. "
                               f"Allowed values are: {', '.join(sorted(allowed_auth_modes))}."
                    )
                existing_additional_config = { **existing_additional_config, "auth_mode": auth_mode }

            if credentials.get("service_account_json"):
                raw_key = credentials["service_account_json"]
                # Fail here rather than at the first inference call: a truncated
                # paste or a wrong file is the most likely setup mistake, and
                # the provider form can surface it immediately.
                try:
                    parsed_key = json.loads(raw_key)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Vertex service account key is not valid JSON: {exc}"
                    )
                if not isinstance(parsed_key, dict) or not parsed_key.get("private_key"):
                    raise HTTPException(
                        status_code=400,
                        detail="Vertex service account key JSON is missing 'private_key' — "
                               "paste the whole key file."
                    )
                from app.core.egress import check_google_token_uri
                from app.core.url_safety import UnsafeURLError
                try:
                    check_google_token_uri(parsed_key)
                except UnsafeURLError as exc:
                    raise HTTPException(status_code=400, detail=f"Vertex service account key: {exc}")
                api_key = raw_key
                # A key file names its own project; adopt it when the admin
                # left the field blank so the common case needs one paste.
                if not existing_additional_config.get("project_id") and parsed_key.get("project_id"):
                    existing_additional_config = {
                        **existing_additional_config,
                        "project_id": parsed_key["project_id"],
                    }

        # All providers: custom outbound headers + per-user identity forwarding
        # (non-secret → additional_config, mirroring MCP connections). Present
        # keys replace the stored value; empty clears it.
        if "headers" in credentials or "header_injection" in credentials:
            try:
                clean_headers, clean_rules = validate_header_config(
                    credentials.get("headers") if "headers" in credentials
                    else existing_additional_config.get("headers"),
                    [r.dict() if hasattr(r, "dict") else r for r in credentials.get("header_injection") or []]
                    if "header_injection" in credentials
                    else existing_additional_config.get("header_injection"),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if clean_headers:
                existing_additional_config = { **existing_additional_config, "headers": clean_headers }
            else:
                existing_additional_config.pop("headers", None)
            if clean_rules:
                existing_additional_config = { **existing_additional_config, "header_injection": clean_rules }
            else:
                existing_additional_config.pop("header_injection", None)
        provider.additional_config = existing_additional_config if existing_additional_config else None

        # Only (re-)encrypt credentials when a new key/secret is provided
        if api_key is not None or api_secret is not None:
            # If only one of them provided, keep the other as existing if present
            try:
                existing_api_key, existing_api_secret = provider.decrypt_credentials()
            except Exception:
                existing_api_key, existing_api_secret = None, None

            effective_api_key = api_key if api_key is not None else existing_api_key
            effective_api_secret = api_secret if api_secret is not None else existing_api_secret
            provider.encrypt_credentials(effective_api_key, effective_api_secret)

    async def _disable_models(
        self, 
        db: AsyncSession,
        organization: Organization,
        provider: LLMProvider
    ):
        for model in provider.models:
            model.is_enabled = False
            db.add(model)
        await db.commit()

    async def _update_models(
        self, 
        db: AsyncSession,
        organization: Organization,
        provider: LLMProvider,
        current_user: User,
        models: list[LLMModelSchema],
        *,
        as_manager: bool = False,
    ):
        # A soft-deleted model of this provider (a stale dialog can echo one
        # back) is dropped here, once, for both the manager check and the
        # writes below — it must never be updated or re-enabled.
        deleted_ids = {str(m.id) for m in (provider.models or []) if m.deleted_at is not None}
        models = [m for m in (models or []) if not (m.id and str(m.id) in deleted_ids)]
        if as_manager:
            await self._check_manager_model_changes(db, organization, provider, models)
        # Check if org already has default models (needed for new model creation)
        existing_default = await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.is_default == True)
        )
        # .first() (not scalar_one_or_none) so an org that already has more than
        # one default model doesn't blow up here — we only need to know one exists.
        has_default_model = existing_default.scalars().first() is not None
        existing_small_default = await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(getattr(LLMModel, "is_small_default") == True)
        )
        # Same here: tolerate multiple small-default rows instead of raising.
        has_small_default_model = existing_small_default.scalars().first() is not None

        for model in models:
            # If model has an ID, update existing model
            if model.id:
                # Only this provider's own models can be edited through it.
                db_model = await db.execute(
                    select(LLMModel).filter(
                        LLMModel.id == model.id,
                        LLMModel.provider_id == provider.id,
                    )
                )
                db_model = db_model.scalar_one_or_none()

                if not db_model:
                    raise HTTPException(status_code=404, detail="Model not found")

                # Update fields that can be changed. Note `name` is deliberately
                # NOT among them: the provider dialog echoes back whatever name
                # it loaded, so honoring it here would let a stale dialog undo a
                # rename made through PATCH /llm/models/{id}. Renames go through
                # update_model only; this path just leaves the stored name alone.
                if db_model.is_enabled != model.is_enabled:
                    # A model a provider manager turns on starts restricted.
                    if as_manager and model.is_enabled and not db_model.is_restricted:
                        db_model.is_restricted = True
                    db_model.is_enabled = model.is_enabled
                    db.add(db_model)
                
                # Optional token/pricing/vision fields
                # For preset models: sync from LLM_MODEL_DETAILS (not updatable by clients)
                # For custom models: allow clients to optionally set these values
                catalog = next(
                    (m for m in LLM_MODEL_DETAILS if m["model_id"] == db_model.model_id and m["provider_type"] == provider.provider_type),
                    None
                )
                # A non-null vision override from the client is honored for both preset and custom models.
                if getattr(model, "supports_vision_override", None) is not None:
                    db_model.supports_vision_override = model.supports_vision_override
                # Same for the image-generation override (mark/unmark as an image model).
                if getattr(model, "supports_image_generation_override", None) is not None:
                    db_model.supports_image_generation_override = model.supports_image_generation_override
                # Same for a context-window override.
                if getattr(model, "context_window_tokens_override", None) is not None:
                    db_model.context_window_tokens_override = model.context_window_tokens_override
                if db_model.is_preset:
                    if catalog:
                        if catalog.get("context_window_tokens") is not None:
                            db_model.context_window_tokens = catalog["context_window_tokens"]
                        if catalog.get("max_output_tokens") is not None:
                            db_model.max_output_tokens = catalog["max_output_tokens"]
                        if catalog.get("input_cost_per_million_tokens_usd") is not None:
                            db_model.input_cost_per_million_tokens_usd = self._resolve_cost(
                                db_model.input_cost_per_million_tokens_usd_override,
                                catalog["input_cost_per_million_tokens_usd"],
                            )
                        if catalog.get("output_cost_per_million_tokens_usd") is not None:
                            db_model.output_cost_per_million_tokens_usd = self._resolve_cost(
                                db_model.output_cost_per_million_tokens_usd_override,
                                catalog["output_cost_per_million_tokens_usd"],
                            )
                    catalog_vision = catalog.get("supports_vision", False) if catalog else db_model.supports_vision
                    db_model.supports_vision = self._resolve_supports_vision(
                        db_model.supports_vision_override, catalog_vision
                    )
                    catalog_image = catalog.get("supports_image_generation", False) if catalog else db_model.supports_image_generation
                    db_model.supports_image_generation = self._resolve_supports_vision(
                        db_model.supports_image_generation_override, catalog_image
                    )
                else:
                    # Custom models: user values take precedence; fall back to catalog when model_id+provider_type match.
                    if getattr(model, "context_window_tokens", None) is not None:
                        db_model.context_window_tokens = model.context_window_tokens
                    elif catalog and catalog.get("context_window_tokens") is not None:
                        db_model.context_window_tokens = catalog["context_window_tokens"]
                    if getattr(model, "max_output_tokens", None) is not None:
                        db_model.max_output_tokens = model.max_output_tokens
                    elif catalog and catalog.get("max_output_tokens") is not None:
                        db_model.max_output_tokens = catalog["max_output_tokens"]
                    # Prices are an admin's call: a provider manager's save keeps
                    # the stored prices (no catalog fallback over an admin-set price).
                    if as_manager:
                        pass
                    elif getattr(model, "input_cost_per_million_tokens_usd", None) is not None:
                        db_model.input_cost_per_million_tokens_usd = model.input_cost_per_million_tokens_usd
                    elif catalog and catalog.get("input_cost_per_million_tokens_usd") is not None:
                        db_model.input_cost_per_million_tokens_usd = catalog["input_cost_per_million_tokens_usd"]
                    if as_manager:
                        pass
                    elif getattr(model, "output_cost_per_million_tokens_usd", None) is not None:
                        db_model.output_cost_per_million_tokens_usd = model.output_cost_per_million_tokens_usd
                    elif catalog and catalog.get("output_cost_per_million_tokens_usd") is not None:
                        db_model.output_cost_per_million_tokens_usd = catalog["output_cost_per_million_tokens_usd"]
                    base_vision = bool(getattr(model, "supports_vision", False)) or (
                        catalog.get("supports_vision", False) if catalog else False
                    )
                    db_model.supports_vision = self._resolve_supports_vision(
                        db_model.supports_vision_override, base_vision
                    )
                    base_image = bool(getattr(model, "supports_image_generation", False)) or (
                        catalog.get("supports_image_generation", False) if catalog else False
                    )
                    db_model.supports_image_generation = self._resolve_supports_vision(
                        db_model.supports_image_generation_override, base_image
                    )

                # A non-null context-window override always wins over catalog/user values
                # (this is what keeps preset models from re-syncing back to the catalog size).
                if db_model.context_window_tokens_override is not None:
                    db_model.context_window_tokens = int(db_model.context_window_tokens_override)

                db.add(db_model)
            else:
                # If model doesn't have an ID, create new model
                # For preset models: get context_window_tokens, pricing, and vision from LLM_MODEL_DETAILS
                # For custom models: allow clients to optionally set these values
                context_window_tokens = None
                max_output_tokens = None
                input_cost = None
                output_cost = None
                supports_vision = False

                catalog = next(
                    (m for m in LLM_MODEL_DETAILS if m["model_id"] == model.model_id and m["provider_type"] == provider.provider_type),
                    None
                )
                if model.is_preset:
                    if catalog:
                        if catalog.get("context_window_tokens") is not None:
                            context_window_tokens = catalog["context_window_tokens"]
                        if catalog.get("max_output_tokens") is not None:
                            max_output_tokens = catalog["max_output_tokens"]
                        if catalog.get("input_cost_per_million_tokens_usd") is not None:
                            input_cost = catalog["input_cost_per_million_tokens_usd"]
                        if catalog.get("output_cost_per_million_tokens_usd") is not None:
                            output_cost = catalog["output_cost_per_million_tokens_usd"]
                        supports_vision = catalog.get("supports_vision", False)
                else:
                    # User values take precedence; fall back to catalog when model_id+provider_type match.
                    context_window_tokens = getattr(model, "context_window_tokens", None) or (catalog.get("context_window_tokens") if catalog else None)
                    max_output_tokens = getattr(model, "max_output_tokens", None) or (catalog.get("max_output_tokens") if catalog else None)
                    input_cost = getattr(model, "input_cost_per_million_tokens_usd", None) or (catalog.get("input_cost_per_million_tokens_usd") if catalog else None)
                    output_cost = getattr(model, "output_cost_per_million_tokens_usd", None) or (catalog.get("output_cost_per_million_tokens_usd") if catalog else None)
                    supports_vision = getattr(model, "supports_vision", False) or (catalog.get("supports_vision", False) if catalog else False)

                # A non-null vision override from the client wins over the catalog default.
                supports_vision_override = getattr(model, "supports_vision_override", None)
                supports_vision = self._resolve_supports_vision(supports_vision_override, supports_vision)
                # Same for a context-window override.
                context_window_tokens_override = getattr(model, "context_window_tokens_override", None)
                context_window_tokens = self._resolve_context_window(context_window_tokens_override, context_window_tokens)

                kind = _prepare_model_kind(provider.provider_type, model)
                # Set as default if org has no default and this model is enabled
                # (never a decision or transcription model — they cannot chat).
                is_chat = kind not in GENERAL_CHAT_EXCLUDED_KINDS
                should_be_default = not has_default_model and model.is_enabled and is_chat
                should_be_small_default = not has_small_default_model and model.is_enabled and is_chat

                db_model = LLMModel(
                    name=model.name or (catalog["name"] if catalog else None) or model.model_id,
                    model_id=model.model_id,
                    provider=provider,
                    organization_id=organization.id,
                    is_enabled=model.is_enabled,
                    is_custom=model.is_custom,
                    is_preset=model.is_preset,
                    is_default=should_be_default,
                    is_small_default=should_be_small_default,
                    supports_vision=supports_vision,
                    supports_vision_override=supports_vision_override,
                    context_window_tokens=context_window_tokens,
                    context_window_tokens_override=context_window_tokens_override,
                    max_output_tokens=max_output_tokens,
                    input_cost_per_million_tokens_usd=input_cost,
                    output_cost_per_million_tokens_usd=output_cost,
                    model_kind=kind,
                    config=(getattr(model, "config", None) or None) if kind == "decision" else None,
                )
                db.add(db_model)
                
                # Update flags so subsequent models don't also become default
                if should_be_default:
                    has_default_model = True
                if should_be_small_default:
                    has_small_default_model = True

        # No commit here: update_provider commits the whole save (provider
        # settings + models) once, so a refused save leaves nothing behind.
        await db.flush()
    
    async def set_default_model(
        self, 
        db: AsyncSession,
        current_user: User,
        organization: Organization,
        model_id: str,
        small: bool = False
    ):
        default_model = await db.execute(
            select(LLMModel).filter(
                LLMModel.id == model_id,
                LLMModel.organization_id == organization.id,
                LLMModel.deleted_at.is_(None),
            )
        )
        default_model = default_model.scalar_one_or_none()

        if not default_model:
            raise HTTPException(status_code=404, detail="Model not found")
        
        if default_model.model_kind == "agent":
            raise HTTPException(400, "Promote the trained model before setting a workspace default")
        if (default_model.config or {}).get("training_agent_ids"):
            from app.core.permission_resolver import user_can_use_model
            if not await user_can_use_model(db, current_user.id, organization.id, default_model):
                raise HTTPException(403, "Model access required")
        if not default_model.is_enabled:
            raise HTTPException(status_code=400, detail="Model is not enabled")

        # Image-generation models are not chat models — they can never be the
        # org's default or small default.
        if getattr(default_model, "model_kind", "chat") == "decision":
            raise HTTPException(
                status_code=400,
                detail="Decision models cannot be set as the default or small default model.",
            )
        if getattr(default_model, "supports_image_generation", False):
            raise HTTPException(
                status_code=400,
                detail="Image-generation models cannot be set as the default or small default model.",
            )
        if getattr(default_model, "model_kind", "chat") == TRANSCRIPTION_KIND:
            raise HTTPException(
                status_code=400,
                detail="Transcription models cannot be set as the default or small default model.",
            )

        org_models = await db.execute(
            select(LLMModel).filter(LLMModel.organization_id == organization.id)
        )
        org_models = org_models.unique().scalars().all()

        if small:
            for model in org_models:
                model.is_small_default = False
                db.add(model)
            default_model.is_small_default = True
        else:
            for model in org_models:
                model.is_default = False
                db.add(model)
            default_model.is_default = True

        db.add(default_model)
        await db.commit()

        logger.info("LLM default model set: id=%s, name=%s, model_id=%s, small=%s, org_id=%s", default_model.id, default_model.name, default_model.model_id, small, organization.id)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="llm_model.set_default",
                user_id=str(current_user.id),
                resource_type="llm_model",
                resource_id=str(default_model.id),
                details={"name": default_model.name, "model_id": default_model.model_id, "small": small},
            )
        except Exception:
            pass

        return {"success": True}
    
    async def get_default_model(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        is_small: bool = False
    ):
        """Default model for a caller, ignoring their personal preference.

        Resolution (each step skipped when stale or not usable by the caller):
        1. is_small only: the small default of the caller's groups (by group
           priority), then the org small default;
        2. the default of the caller's groups (by group priority);
        3. the org default;
        4. the first enabled chat model the caller may use.

        With no user (system jobs) group steps are skipped and the org
        defaults are returned as-is, like before.
        """
        resolved = await self.resolve_inherited_default(db, organization, current_user, is_small=is_small)
        return resolved["model"]

    async def _user_groups_with_llm_defaults(self, db: AsyncSession, organization: Organization, user: User):
        """The user's groups that carry an LLM default, highest priority first
        (lower ``default_llm_priority`` wins, ties broken by name)."""
        from app.models.group import Group
        from app.models.group_membership import GroupMembership
        from sqlalchemy import or_
        if user is None:
            return []
        result = await db.execute(
            select(Group)
            .join(GroupMembership, GroupMembership.group_id == Group.id)
            .where(
                GroupMembership.user_id == str(user.id),
                Group.organization_id == str(organization.id),
                or_(Group.default_llm_model_id.isnot(None), Group.small_default_llm_model_id.isnot(None)),
            )
            .order_by(Group.default_llm_priority.asc(), Group.name.asc(), Group.id.asc())
        )
        return list(result.scalars().unique().all())

    async def _live_chat_model(self, db: AsyncSession, organization: Organization, model_id):
        """The model with this id if it is enabled, on a live provider, in the
        org, and a chat model — else None."""
        if not model_id:
            return None
        result = await db.execute(
            select(LLMModel)
            .join(LLMModel.provider)
            .filter(LLMModel.id == str(model_id))
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.deleted_at == None)
            .filter(LLMModel.is_enabled == True)
            .filter(LLMModel.supports_image_generation == False)
            .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
            .filter(LLMProvider.deleted_at == None)
            .filter(LLMProvider.is_enabled == True)
        )
        return result.unique().scalar_one_or_none()

    async def resolve_inherited_default(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
        is_small: bool = False,
    ) -> dict:
        """Resolve the default a caller inherits (no personal preference).

        Returns ``{"model", "source", "group_id", "group_name"}`` where source
        is "group", "org", "fallback" or None (nothing usable).
        """
        from app.core.permission_resolver import llm_access_control_active, user_can_use_model
        enforce = llm_access_control_active()

        async def _usable(m) -> bool:
            if m is None:
                return False
            if (getattr(m, "config", None) or {}).get("training_agent_ids"):
                return bool(user) and await user_can_use_model(db, user.id, organization.id, m)
            if user is None or not enforce or not getattr(m, "is_restricted", False):
                return True
            return await user_can_use_model(db, user.id, organization.id, m)

        def _out(model, source, group=None):
            return {
                "model": model,
                "source": source,
                "group_id": str(group.id) if group is not None else None,
                "group_name": group.name if group is not None else None,
            }

        groups = await self._user_groups_with_llm_defaults(db, organization, user)

        if is_small:
            for g in groups:
                m = await self._live_chat_model(db, organization, g.small_default_llm_model_id)
                if await _usable(m):
                    return _out(m, "group", g)
            small_default = (await db.execute(
                select(LLMModel)
                .filter(LLMModel.organization_id == organization.id)
                .filter(getattr(LLMModel, "is_small_default") == True)
                .filter(LLMModel.is_enabled == True)
                .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
            )).scalars().first()
            # .first() so a duplicated small-default flag resolves to one model
            # instead of raising MultipleResultsFound on the hot completion path.
            if await _usable(small_default):
                return _out(small_default, "org")

        for g in groups:
            m = await self._live_chat_model(db, organization, g.default_llm_model_id)
            if await _usable(m):
                return _out(m, "group", g)

        default_model = (await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.is_default == True)
            .filter(LLMModel.is_enabled == True)
            .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
        )).scalars().first()
        if await _usable(default_model):
            return _out(default_model, "org")

        # Fallback when nothing above is usable (no default set, or the org
        # default is restricted and the caller has no group default): the
        # first enabled chat model the caller may use. Unrestricted models
        # come first; with no user (system jobs) only unrestricted models
        # qualify.
        candidates = await db.execute(
            select(LLMModel)
            .join(LLMModel.provider)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.is_enabled == True)
            .filter(LLMModel.deleted_at == None)
            .filter(LLMModel.supports_image_generation == False)
            .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
            .filter(LLMProvider.is_enabled == True)
            .filter(LLMProvider.deleted_at == None)
            .order_by(LLMModel.is_restricted.asc(), LLMModel.created_at.asc(), LLMModel.id.asc())
        )
        for model in candidates.unique().scalars().all():
            if user is None and enforce and model.is_restricted:
                continue
            if await _usable(model):
                return _out(model, "fallback")
        return _out(None, None)

    async def get_user_default_model_id(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
    ) -> str | None:
        """Raw per-user default preference (membership column). May be stale —
        callers that need a usable model go through get_default_model_for_user."""
        from app.models.membership import Membership
        result = await db.execute(
            select(Membership.default_llm_model_id).where(
                Membership.user_id == str(user.id),
                Membership.organization_id == str(organization.id),
            )
        )
        row = result.first()
        return row[0] if row else None

    async def get_default_model_for_user(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
    ):
        """Effective default model for interactive flows.

        The user's per-org default wins when it is still enabled, its provider
        is alive, and the user can still use it (a model can become restricted
        after being picked). Anything stale falls back silently to the org
        default — a user preference must never break chat.
        """
        if user is not None:
            preferred_id = await self.get_user_default_model_id(db, organization, user)
            if preferred_id:
                result = await db.execute(
                    select(LLMModel)
                    .join(LLMModel.provider)
                    .filter(LLMModel.id == preferred_id)
                    .filter(LLMModel.organization_id == organization.id)
                    .filter(LLMModel.deleted_at == None)
                    .filter(LLMModel.is_enabled == True)
                    .filter(LLMModel.supports_image_generation == False)
                    .filter(LLMModel.model_kind.notin_(GENERAL_CHAT_EXCLUDED_KINDS))
                    .filter(LLMProvider.deleted_at == None)
                    .filter(LLMProvider.is_enabled == True)
                )
                model = result.unique().scalar_one_or_none()
                if model is not None:
                    from app.core.permission_resolver import user_can_use_model
                    if await user_can_use_model(db, user.id, organization.id, model):
                        return model
        return await self.get_default_model(db, organization, user)

    async def set_user_default_model(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
        model_id: str | None,
    ) -> str | None:
        """Set (or clear, with None) the current user's default model.

        Unlike resolution, setting is strict: the model must exist in the org,
        be enabled, and be usable by this user — restricted models require a
        grant even though org defaults would bypass that check elsewhere.
        """
        from app.models.membership import Membership

        if model_id:
            result = await db.execute(
                select(LLMModel)
                .join(LLMModel.provider)
                .filter(LLMModel.id == model_id)
                .filter(LLMModel.organization_id == organization.id)
                .filter(LLMModel.deleted_at == None)
                .filter(LLMProvider.deleted_at == None)
                .filter(LLMProvider.is_enabled == True)
            )
            model = result.unique().scalar_one_or_none()
            if model is None:
                raise HTTPException(status_code=404, detail="Model not found")
            if not model.is_enabled:
                raise HTTPException(status_code=400, detail="Model is not enabled")
            _reject_image_model(model)
            _reject_decision_model(model, "chat")
            from app.core.permission_resolver import user_can_use_model
            if not await user_can_use_model(db, user.id, organization.id, model):
                raise HTTPException(status_code=403, detail="You do not have access to this model")

        result = await db.execute(
            select(Membership).where(
                Membership.user_id == str(user.id),
                Membership.organization_id == str(organization.id),
            )
        )
        membership = result.scalars().first()
        if membership is None:
            raise HTTPException(status_code=404, detail="Membership not found")

        membership.default_llm_model_id = str(model_id) if model_id else None
        db.add(membership)
        await db.commit()
        return membership.default_llm_model_id

    async def get_default_model_for_report(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
        report,
    ):
        """Effective default model for a completion run in a given report.

        Precedence: the report-level override wins when it is still enabled, its
        provider is alive, and the user running the completion can use it (a
        model can be disabled/restricted after being picked, or set by a
        teammate with access this user lacks). Anything stale falls back
        silently to the per-user default, then the org default — a report
        preference must never break chat. This mirrors
        get_default_model_for_user, layered one tier above it.
        """
        report_model_id = getattr(report, "model_id", None) if report is not None else None
        if report_model_id:
            result = await db.execute(
                select(LLMModel)
                .join(LLMModel.provider)
                .filter(LLMModel.id == report_model_id)
                .filter(LLMModel.organization_id == organization.id)
                .filter(LLMModel.deleted_at == None)
                .filter(LLMModel.is_enabled == True)
                .filter(LLMModel.supports_image_generation == False)
                # A trained agent model is only honored in a chat opened to
                # test it (_allow_agent_model, below).
                .filter(LLMModel.model_kind.notin_(NON_CHAT_MODEL_KINDS))
                .filter(LLMProvider.deleted_at == None)
                .filter(LLMProvider.is_enabled == True)
            )
            model = result.unique().scalar_one_or_none()
            if model is not None and model.model_kind == "agent":
                from app.services.model_training import scope
                agents = await scope.report_agents(db, report)
                if not await _allow_agent_model(db, organization, user, model, agents):
                    model = None
            if model is not None:
                # No user (system/scheduled path) → honor the report model as-is;
                # with a user, gate on their access like the user-default path.
                if user is None:
                    if (model.config or {}).get("training_agent_ids"):
                        return await self.get_default_model_for_user(db, organization, user)
                    return model
                from app.core.permission_resolver import user_can_use_model
                if await user_can_use_model(db, user.id, organization.id, model):
                    return model
        return await self.get_default_model_for_user(db, organization, user)

    async def validate_model_for_user(
        self,
        db: AsyncSession,
        organization: Organization,
        user: User,
        model_id: str,
        *,
        agents=None,
    ) -> LLMModel:
        """Strict validation used when a user *sets* a model reference (e.g. the
        report-level override). Unlike resolution, this raises: the model must
        exist in the org, be enabled, and be usable by this user — restricted
        models require a grant even though defaults bypass that check at read
        time. Returns the validated model.
        """
        result = await db.execute(
            select(LLMModel)
            .join(LLMModel.provider)
            .filter(LLMModel.id == model_id)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.deleted_at == None)
            .filter(LLMProvider.deleted_at == None)
            .filter(LLMProvider.is_enabled == True)
        )
        model = result.unique().scalar_one_or_none()
        if model is None:
            raise HTTPException(status_code=404, detail="Model not found")
        if not model.is_enabled:
            raise HTTPException(status_code=400, detail="Model is not enabled")
        if not await _allow_agent_model(db, organization, user, model, agents):
            _reject_image_model(model)
        _reject_decision_model(model, "chat")
        if user is not None:
            from app.core.permission_resolver import user_can_use_model
            if not await user_can_use_model(db, user.id, organization.id, model):
                raise HTTPException(status_code=403, detail="You do not have access to this model")
        return model

    async def set_default_models_from_config(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User
    ):
        if not settings.bow_config.default_llm:
            return
        
        for llm_config in settings.bow_config.default_llm:
            api_key = llm_config.api_key
            api_secret = ""

            provider = LLMProvider(
                name=llm_config.provider_name,
                provider_type=llm_config.provider_type,
                organization_id=organization.id,
                is_preset=True,
                use_preset_credentials=True
            )
            provider.encrypt_credentials(api_key, api_secret)

            db.add(provider)
            
            # Create models for this provider
            for model_config in llm_config.models:
                # Extract model_id and name from the config
                model_id = model_config.model_id
                model_name = model_config.model_name
                is_default = model_config.is_default
                is_enabled = model_config.is_enabled
                is_small_default = model_config.is_small_default

                # Get context_window_tokens, pricing, and vision from LLM_MODEL_DETAILS if available
                model_details = next(
                    (m for m in LLM_MODEL_DETAILS if m["model_id"] == model_id),
                    None
                )
                context_window_tokens = model_details.get("context_window_tokens") if model_details else None
                max_output_tokens = model_details.get("max_output_tokens") if model_details else None
                input_cost = model_details.get("input_cost_per_million_tokens_usd") if model_details else None
                output_cost = model_details.get("output_cost_per_million_tokens_usd") if model_details else None
                supports_vision = model_details.get("supports_vision", False) if model_details else False

                model = LLMModel(
                    name=model_name,
                    model_id=model_id,
                    provider=provider,
                    organization_id=organization.id,
                    is_preset=True,
                    is_enabled=is_enabled,
                    is_default=is_default,
                    is_small_default=is_small_default,
                    supports_vision=supports_vision,
                    context_window_tokens=context_window_tokens,
                    max_output_tokens=max_output_tokens,
                    input_cost_per_million_tokens_usd=input_cost,
                    output_cost_per_million_tokens_usd=output_cost
                )
                db.add(model)

        await db.commit()
        
    @staticmethod
    def _resolve_supports_vision(override, catalog_value) -> bool:
        """Effective vision flag: a non-null admin override always wins over the catalog."""
        if override is not None:
            return bool(override)
        return bool(catalog_value)

    @staticmethod
    def _resolve_context_window(override, catalog_value):
        """Effective context window: a non-null admin override always wins over the catalog."""
        if override is not None:
            return int(override)
        return catalog_value

    @staticmethod
    def _resolve_cost(override, catalog_value):
        """Effective per-million-token USD cost: a non-null admin override always wins over the catalog."""
        if override is not None:
            return float(override)
        return catalog_value

    @staticmethod
    def _apply_catalog_model_details(model: LLMModel, model_data: dict, *, sync_enabled: bool = False) -> None:
        model.name = model_data["name"]
        model.model_kind = model_data.get("model_kind", "chat")
        model.is_preset = model_data.get("is_preset", True)
        if sync_enabled:
            model.is_enabled = model_data.get("is_enabled", True)
        # Respect an admin's manual vision override so it survives catalog re-syncs.
        model.supports_vision = LLMService._resolve_supports_vision(
            getattr(model, "supports_vision_override", None),
            model_data.get("supports_vision", False),
        )
        # Image generation follows the catalog the same way, admin override first.
        # Without this a synced image model stayed unflagged: invisible to the
        # generate_image tool and listed as a chat model.
        model.supports_image_generation = LLMService._resolve_supports_vision(
            getattr(model, "supports_image_generation_override", None),
            model_data.get("supports_image_generation", False),
        )
        # Same for the context window: an admin-set size survives catalog re-syncs.
        model.context_window_tokens = LLMService._resolve_context_window(
            getattr(model, "context_window_tokens_override", None),
            model_data.get("context_window_tokens"),
        )
        if "max_output_tokens" in model_data:
            model.max_output_tokens = model_data.get("max_output_tokens")
        # Same for pricing: an admin-corrected rate survives catalog re-syncs.
        model.input_cost_per_million_tokens_usd = LLMService._resolve_cost(
            getattr(model, "input_cost_per_million_tokens_usd_override", None),
            model_data.get("input_cost_per_million_tokens_usd"),
        )
        model.output_cost_per_million_tokens_usd = LLMService._resolve_cost(
            getattr(model, "output_cost_per_million_tokens_usd_override", None),
            model_data.get("output_cost_per_million_tokens_usd"),
        )

    async def _sync_provider_with_latest_models(
        self,
        db: AsyncSession,
        provider: LLMProvider,
        organization: Organization,
        customer_managed: bool = False,
    ):
        """Sync a provider with the latest models from LLM_MODEL_DETAILS.

        ``customer_managed`` marks a bring-your-own-key provider the admin
        created and curates. The catalog is still the source of truth for
        model *metadata* and for which models exist, but the admin's choices
        win over the catalog's opinions:
          - a model the admin disabled stays disabled (no enabled-state sync),
          - a model the admin deleted stays deleted (tombstones honored),
          - the org's default/small-default models are never re-pointed —
            except as a safety net when the org would otherwise be left with
            no enabled default at all (e.g. its default model id was retired
            from the catalog).
        New catalog models are added enabled for both kinds of provider.
        """
        available_models = [
            model for model in LLM_MODEL_DETAILS
            if model["provider_type"] == provider.provider_type
        ]
        catalog_by_id = {model["model_id"]: model for model in available_models}

        all_rows = (await db.execute(
            select(LLMModel)
            .filter(LLMModel.provider_id == provider.id)
        )).unique().scalars().all()
        provider_models = [m for m in all_rows if m.deleted_at is None]
        existing_by_id = {model.model_id: model for model in provider_models}
        # On customer-managed providers a soft-deleted row is a tombstone: the
        # admin removed that model on purpose, so the add-missing pass below
        # must not resurrect it. Preset (BOW-managed) providers keep the
        # historical recreate-anything-missing behavior.
        blocked_ids = (
            {m.model_id for m in all_rows if m.deleted_at is not None}
            if customer_managed else set()
        )

        provider_had_default = any(model.is_default for model in provider_models)
        provider_had_small_default = any(model.is_small_default for model in provider_models)

        for model in provider_models:
            model_data = catalog_by_id.get(model.model_id)
            if not model.is_preset:
                continue
            # Preset row whose id left the catalog. On a BOW-managed preset
            # provider the catalog is an exhaustive mirror, so a missing id
            # means the provider retired the model and every call to it is a
            # permanent 404 that no retry or fallback can heal: disable it and
            # surrender the default flags — the promotion below then moves the
            # org onto the catalog's current default instead of leaving it
            # pinned to a dead id. On a customer-managed provider the catalog
            # is only a curated subset — ids that fell out of it (e.g. older
            # dated Anthropic snapshots) are usually still perfectly valid at
            # the provider, and force-disabling them on every models-list load
            # would silently revert the admin's enable toggle forever. Leave
            # those rows exactly as the admin set them. Custom models (skipped
            # above) stay untouched; the row itself is kept so history and
            # usage records still resolve.
            if not model_data:
                if customer_managed:
                    continue
                model.is_enabled = False
                model.is_default = False
                model.is_small_default = False
                db.add(model)
                continue

            # Customer-managed: refresh catalog metadata but never sync the
            # enabled flag (the admin's on/off choices stand) and never strip
            # the admin's default flags to match catalog opinion.
            self._apply_catalog_model_details(model, model_data, sync_enabled=not customer_managed)
            if not customer_managed:
                if not model_data.get("is_default", False) or not model.is_enabled:
                    model.is_default = False
                if not model_data.get("is_small_default", False) or not model.is_enabled:
                    model.is_small_default = False
            db.add(model)

        # Add any missing models. On customer-managed providers only usable
        # (catalog-enabled) models are added — a catalog entry that ships
        # disabled would just clutter the admin's curated list with a dead row.
        # Preset providers keep the full catalog mirror.
        for model_data in available_models:
            if customer_managed and not model_data.get("is_enabled", True):
                continue
            if model_data["model_id"] not in existing_by_id and model_data["model_id"] not in blocked_ids:
                model = LLMModel(
                    name=model_data["name"],
                    model_id=model_data["model_id"],
                    is_preset=model_data["is_preset"],
                    is_enabled=model_data["is_enabled"],
                    provider=provider,
                    organization_id=organization.id,
                    is_default=False,
                    is_small_default=False,
                    supports_vision=model_data.get("supports_vision", False),
                    supports_image_generation=model_data.get("supports_image_generation", False),
                    model_kind=model_data.get("model_kind", "chat"),
                    context_window_tokens=model_data.get("context_window_tokens"),
                    max_output_tokens=model_data.get("max_output_tokens"),
                    input_cost_per_million_tokens_usd=model_data.get("input_cost_per_million_tokens_usd"),
                    output_cost_per_million_tokens_usd=model_data.get("output_cost_per_million_tokens_usd")
                )
                db.add(model)
                provider_models.append(model)
                existing_by_id[model.model_id] = model

        await db.flush()

        org_models_result = await db.execute(
            select(LLMModel)
            .filter(LLMModel.organization_id == organization.id)
            .filter(LLMModel.deleted_at == None)
        )
        org_models = org_models_result.unique().scalars().all()

        default_data = next(
            (model for model in available_models if model.get("is_default") and model.get("is_enabled", True)),
            None,
        )
        desired_default = existing_by_id.get(default_data["model_id"]) if default_data else None
        has_enabled_default = any(model.is_default and model.is_enabled for model in org_models)
        # Customer-managed providers never have their default re-pointed to the
        # catalog's pick — promotion runs only as a safety net when the org has
        # no enabled default left (e.g. its default's model id was retired).
        default_promotion_allowed = (
            (not has_enabled_default) if customer_managed
            else (provider_had_default or not has_enabled_default)
        )
        if desired_default and desired_default.is_enabled and default_promotion_allowed:
            for model in org_models:
                model.is_default = False
                db.add(model)
            desired_default.is_default = True
            db.add(desired_default)

        small_default_data = next(
            (model for model in available_models if model.get("is_small_default") and model.get("is_enabled", True)),
            None,
        )
        desired_small_default = existing_by_id.get(small_default_data["model_id"]) if small_default_data else None
        has_enabled_small_default = any(model.is_small_default and model.is_enabled for model in org_models)
        small_default_promotion_allowed = (
            (not has_enabled_small_default) if customer_managed
            else (provider_had_small_default or not has_enabled_small_default)
        )
        if desired_small_default and desired_small_default.is_enabled and small_default_promotion_allowed:
            for model in org_models:
                model.is_small_default = False
                db.add(model)
            desired_small_default.is_small_default = True
            db.add(desired_small_default)
        
    async def _effective_provider(
        self,
        db: AsyncSession,
        organization: Organization,
        *,
        provider_type: str,
        name: Optional[str],
        credentials: dict,
        provider_id: Optional[str] = None,
        as_manager: bool = False,
    ):
        """An in-memory provider for one outbound call (no DB writes), and the
        saved provider it was built from, if any.

        A saved provider's key and settings are the base; ``credentials`` go on
        top. A stored key is used only while the destination is unchanged."""
        # When testing an already-saved provider, load it so blank credential
        # fields fall back to the stored (encrypted) values.
        stored_provider = None
        if provider_id:
            result = await db.execute(
                select(LLMProvider)
                .filter(LLMProvider.id == provider_id)
                .filter(LLMProvider.organization_id == organization.id)
                .filter(LLMProvider.deleted_at == None)
            )
            stored_provider = result.unique().scalar_one_or_none()
            if stored_provider is None:
                raise HTTPException(status_code=404, detail="Provider not found")

        # Build an in-memory provider based on the payload (no DB writes)
        provider_obj = LLMProvider(
            name=name,
            provider_type=provider_type,
            organization_id=organization.id,
            is_preset=False,
            is_enabled=True,
            use_preset_credentials=False,
            additional_config=None
        )

        # Seed encrypted credentials + config from the saved provider; any
        # credentials supplied in the payload override these below.
        if stored_provider is not None:
            # The stored secret is bound to the stored provider type.
            if provider_type != stored_provider.provider_type:
                raise HTTPException(status_code=400, detail="provider_type does not match the saved provider")
            provider_obj.api_key = stored_provider.api_key
            provider_obj.api_secret = stored_provider.api_secret
            provider_obj.extra_secrets = stored_provider.extra_secrets
            provider_obj.additional_config = dict(stored_provider.additional_config or {})

        # Set credentials and merge provider-specific additional_config
        self._set_provider_credentials(provider_obj, credentials)

        # Same binding as a save: a provider manager can't test the host's own
        # cloud identity against a destination or scope an admin didn't save.
        if as_manager and stored_provider is not None and _host_identity_change(
            stored_provider.provider_type, dict(stored_provider.additional_config or {}),
            dict(provider_obj.additional_config or {}),
        ):
            raise AppError.forbidden(
                ErrorCode.LLM_PROVIDER_HOST_IDENTITY_ADMIN_ONLY,
                "This provider signs in with the server's own cloud identity. Only an admin can change where it connects or switch it to that sign-in.",
            )

        # Never send a stored secret somewhere other than where it was saved
        # for: if the payload moved the destination (endpoint, base URL,
        # TLS verification), drop the stored secrets so
        # only credentials typed into this request are used.
        # A provider manager is also held to the identity the secrets act as
        # (e.g. a Bedrock role), as on save.
        if stored_provider is not None:
            stored_config = stored_provider.additional_config or {}
            new_config = provider_obj.additional_config or {}
            if _config_moved(stored_config, new_config, _DESTINATION_CONFIG_KEYS) or (
                as_manager and _config_moved(
                    stored_config, new_config, _MANAGER_REBIND_CONFIG_KEYS.get(provider_type, {})
                )
            ):
                provider_obj.api_key = None
                provider_obj.api_secret = None
                provider_obj.extra_secrets = None
                # Re-apply the payload: config is unchanged, secrets now come
                # from the payload alone.
                self._set_provider_credentials(provider_obj, credentials)

        return provider_obj, stored_provider

    async def _test_decision_model(self, model: LLMModel) -> dict:
        """Ask a decision model one yes/no question."""
        from app.ai.llm.decisions import DecisionError
        try:
            llm = LLM(model, usage_session_maker=async_session_maker)
            res = await llm.decide(
                "The customer wrote: 'My card was charged twice and I want a refund.'",
                [{"type": "predicate", "name": "refund_request",
                  "instructions": "Is the customer asking for a refund?"}],
                usage_scope="decision.test", should_record=False,
            )
        except (DecisionError, UnsafeURLError) as exc:
            return {"success": False, "message": str(exc)}
        ok = (res.by_name().get("refund_request") or {}).get("type") == "predicate"
        return {
            "success": ok,
            "message": (f"Decision model answered in {res.latency_ms} ms" if ok
                        else "The decision model declined the test question."),
            "checks": [{"name": "decision", "success": ok}],
        }

    async def test_connection(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        provider: LLMProviderTestConnection,
        *,
        as_manager: bool = False,
    ):
        logger.info("Testing LLM connection: provider_type=%s, name=%s, provider_id=%s, org_id=%s, user_id=%s", provider.provider_type, provider.name, getattr(provider, 'provider_id', None), organization.id, current_user.id)

        provider_obj, _ = await self._effective_provider(
            db, organization, provider_type=provider.provider_type, name=provider.name,
            credentials=provider.credentials or {}, provider_id=getattr(provider, 'provider_id', None),
            as_manager=as_manager,
        )

        # Settle what each offered model is before choosing: a decision model is
        # asked a yes/no question, never sent a chat, and one that can answer
        # neither (transcription, images) says nothing about the connection.
        offered = []
        try:
            for m in provider.models or []:
                if not m.get("is_enabled", True) or not m.get("model_id"):
                    continue
                m = dict(m)
                m["model_kind"] = _prepare_model_kind(provider.provider_type, m)
                images = (m.get("supports_image_generation")
                          or (_catalog_model(provider.provider_type, m["model_id"]) or {}).get("supports_image_generation"))
                if m["model_kind"] != TRANSCRIPTION_KIND and not images:
                    offered.append(m)
        except HTTPException as exc:
            return {"success": False, "message": str(exc.detail)}

        def _as_model(m: dict) -> LLMModel:
            return LLMModel(
                name=m.get("name") or m["model_id"],
                model_id=m["model_id"],
                provider=provider_obj,
                organization_id=organization.id,
                is_enabled=True,
                is_custom=m.get("is_custom", False),
                is_preset=m.get("is_preset", False),
                is_default=False,
                model_kind=m["model_kind"],
                config=m.get("config") if m["model_kind"] == "decision" else None,
            )

        selected_model = None
        extra_decision_model = None
        if offered:
            catalog_default = next(
                (m for m in LLM_MODEL_DETAILS if m["provider_type"] == provider.provider_type and m.get("is_default")),
                {}
            ).get("model_id")
            # A chat model speaks for the connection when there is one; then
            # the catalog's default, the payload's default, and any custom row.
            preferred = min(offered, key=lambda m: (
                m["model_kind"] == "decision", m["model_id"] != catalog_default,
                not m.get("is_default"), not m.get("is_custom")))
            selected_model = _as_model(preferred)
            if preferred["model_kind"] != "decision":
                # An added decision model talks to another API of the same
                # endpoint, which the chat test does not reach.
                added = next((m for m in offered if m["model_kind"] == "decision" and m.get("is_custom")), None)
                extra_decision_model = _as_model(added) if added else None

        # Fallback to default/first enabled model for the provider type
        if selected_model is None:
            default_model_data = next(
                (m for m in LLM_MODEL_DETAILS if m["provider_type"] == provider.provider_type and m.get("is_default")),
                None
            )
            if default_model_data is None:
                default_model_data = next(
                    (m for m in LLM_MODEL_DETAILS if m["provider_type"] == provider.provider_type and m.get("is_enabled")),
                    None
                )
            if default_model_data is None:
                raise HTTPException(status_code=400, detail="No available models for the specified provider type")

            selected_model = LLMModel(
                name=default_model_data["name"],
                model_id=default_model_data["model_id"],
                provider=provider_obj,
                organization_id=organization.id,
                is_enabled=True,
                is_custom=False,
                is_preset=bool(default_model_data.get("is_preset", False)),
                is_default=False,
                model_kind=default_model_data.get("model_kind", "chat"),
            )

        # Run a lightweight connection test against the LLM client
        logger.info("Testing LLM connection with model: model_id=%s, provider_type=%s", selected_model.model_id, provider.provider_type)
        if selected_model.model_kind == "decision":
            return await self._test_decision_model(selected_model)
        try:
            llm = LLM(selected_model, usage_session_maker=async_session_maker)
        except UnsafeURLError as e:
            return {"success": False, "message": str(e)}
        result = await llm.test_connection()
        # A plain text reply is not enough: every agent turn sends function
        # tools, and some endpoints accept text but reject tools (e.g. GPT-6
        # on Chat Completions at its default reasoning effort). Check the
        # agent-shaped request too so the admin finds out here, not mid-chat.
        if result.get("success"):
            agent_check = await llm.test_agent_call()
            result["checks"] = [
                {"name": "text", "success": True},
                {"name": "tools", "success": agent_check.get("success", False), "message": agent_check.get("message")},
            ]
            if not agent_check.get("success"):
                result["success"] = False
                result["message"] = (
                    f"Connected, but a tool-calling request failed ({agent_check.get('api')}): "
                    f"{agent_check.get('message')}"
                )
        if result.get("success") and extra_decision_model is not None:
            decision = await self._test_decision_model(extra_decision_model)
            result["checks"] += decision.get("checks") or [{"name": "decision", "success": False, "message": decision["message"]}]
            if not decision["success"]:
                result["success"] = False
                result["message"] = f"Connected, but {extra_decision_model.model_id} did not answer: {decision['message']}"
        if result.get("success"):
            logger.info("LLM connection test passed: provider_type=%s, model_id=%s, org_id=%s", provider.provider_type, selected_model.model_id, organization.id)
        else:
            logger.error("LLM connection test failed: provider_type=%s, model_id=%s, org_id=%s, message=%s", provider.provider_type, selected_model.model_id, organization.id, result.get("message"))
        return result
