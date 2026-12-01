"""Turn what a LiteLLM proxy lists into the models of a LiteLLM provider.

``apply`` is the one write path: the Refresh dialog calls it with the ids an
admin ticked and removed, and so does anything that syncs without an admin.
The proxy is re-read on every write; a request names model ids, never facts.
"""
import asyncio
from datetime import datetime, timezone
from typing import Callable, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm import litellm_discovery
from app.ai.llm.header_injection import static_provider_headers
from app.ai.llm.litellm_discovery import DiscoveredModel, DiscoveryResult, LiteLLMDiscoveryError
from app.ai.llm.reasoning import litellm_meta, reasoning_info
from app.core.url_safety import UnsafeURLError
from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.models.llm_model import DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW, LLMModel
from app.models.llm_provider import LLMProvider
from app.models.organization import Organization
from app.schemas.llm_schema import (
    LiteLLMAutoSyncSettings,
    LiteLLMDiscoveredModel,
    LiteLLMDiscoverRequest,
    LiteLLMDiscoverResponse,
    LiteLLMSyncRequest,
    LiteLLMSyncResponse,
)
from app.services.llm_service import LLMService
from app.settings.logging_config import get_logger
from app.utils.llm_provider_types import LITELLM_MISSING_STREAK_KEY, LITELLM_PROVIDER_TYPE, LITELLM_SEEN_KEY

logger = get_logger(__name__)

SEEN_KEY = LITELLM_SEEN_KEY
SERVER_OWNED_CONFIG_PREFIX = "litellm_"
AUTO_SYNC_ACTOR = "litellm_auto_sync"
AUTO_SYNC_KEY = "litellm_auto_sync"
AUTO_ADD_KEY = "litellm_auto_add"
AUTO_PRUNE_KEY = "litellm_auto_prune"
STATUS_KEY = "litellm_sync_status"
MISSING_STREAK_KEY = LITELLM_MISSING_STREAK_KEY
PRUNE_AFTER_MISSING_SYNCS = 2
AUTO_SYNC_INTERVAL_HOURS = 1
AUTO_SYNC_JOB_ID = "litellm_auto_sync_hourly"
AUTO_SYNC_PROVIDER_TIMEOUT_SECONDS = 120


def disable_auto_sync(provider: LLMProvider) -> bool:
    """Switch automatic sync, add and prune off. True when something was on."""
    config = dict(provider.additional_config or {})
    was_on = any(config.get(k) for k in (AUTO_SYNC_KEY, AUTO_ADD_KEY, AUTO_PRUNE_KEY))
    if was_on or MISSING_STREAK_KEY in config:
        config.update({AUTO_SYNC_KEY: False, AUTO_ADD_KEY: False, AUTO_PRUNE_KEY: False})
        config.pop(MISSING_STREAK_KEY, None)
        provider.additional_config = config
    return was_on

_ERROR_CODES = {
    "unauthorized": ErrorCode.LLM_LITELLM_UNAUTHORIZED,
    "unreachable": ErrorCode.LLM_LITELLM_UNREACHABLE,
    "bad_response": ErrorCode.LLM_LITELLM_BAD_RESPONSE,
}


def _live(provider: Optional[LLMProvider]) -> list[LLMModel]:
    return [m for m in (provider.models or []) if m.deleted_at is None] if provider is not None else []


def _seen(provider: Optional[LLMProvider]) -> set[str]:
    seen = (provider.additional_config or {}).get(SEEN_KEY) if provider is not None else None
    return {i for i in seen if isinstance(i, str)} if isinstance(seen, list) else set()


def _meta(d: DiscoveredModel) -> dict:
    meta = {
        "underlying_model": d.underlying_model,
        "providers": list(d.providers) or None,
        "supports_reasoning": d.supports_reasoning,
        "supported_reasoning_efforts": list(d.supported_reasoning_efforts) if d.supported_reasoning_efforts else None,
    }
    return {k: v for k, v in meta.items() if v is not None}


def model_fields(d: DiscoveredModel) -> dict:
    """A discovered model as the model dict ``LLMService._create_models`` takes."""
    meta = _meta(d)
    return {
        "model_id": d.model_id,
        "name": d.model_id,
        "is_custom": True,
        "is_enabled": True,
        "context_window_tokens": d.context_window_tokens,
        "max_output_tokens": d.max_output_tokens,
        "input_cost_per_million_tokens_usd": d.input_cost_per_million_tokens_usd,
        "output_cost_per_million_tokens_usd": d.output_cost_per_million_tokens_usd,
        "supports_vision": bool(d.supports_vision),
        "config": {"litellm": meta} if meta else None,
    }


def missing_model_ids(provider: LLMProvider, result: DiscoveryResult) -> list[str]:
    """Models of this provider that the proxy no longer serves.

    Only a full answer can say so: an ids-only or empty answer names nothing.
    A model reached through a wildcard route, or listed under another mode,
    is still served."""
    if not result.is_full:
        return []
    return sorted(m.model_id for m in _live(provider)
                  if m.model_kind != "decision" and not result.lists(m.model_id))


def _status(*, ok: bool, error_code: Optional[str] = None, source: Optional[str] = None,
            proxy_model_count: Optional[int] = None, added: Sequence[str] = (), removed: Sequence[str] = (),
            default_missing: Sequence[str] = ()) -> dict:
    """What the provider shows about its last automatic sync. A code, never a message."""
    return {
        "at": datetime.now(timezone.utc).isoformat(), "ok": ok, "error_code": error_code,
        "source": source, "proxy_model_count": proxy_model_count,
        "added": list(added), "removed": list(removed), "default_missing": list(default_missing),
    }


class LiteLLMSyncService:
    def __init__(self):
        self._llm = LLMService()

    @staticmethod
    def _require_litellm(provider: LLMProvider) -> None:
        if provider.provider_type != LITELLM_PROVIDER_TYPE:
            raise AppError.bad_request(ErrorCode.LLM_LITELLM_NOT_A_LITELLM_PROVIDER, "This is not a LiteLLM provider.")

    async def read_proxy(self, provider: LLMProvider) -> DiscoveryResult:
        config = provider.additional_config or {}
        base_url = config.get("base_url")
        if not base_url:
            raise HTTPException(status_code=400, detail="A LiteLLM provider needs a base URL")
        try:
            api_key, _ = provider.decrypt_credentials()
        except Exception:
            api_key = None
        try:
            return await litellm_discovery.discover(
                base_url, api_key or None,
                verify_ssl=config.get("verify_ssl", True) is not False,
                headers=static_provider_headers(config),
            )
        except LiteLLMDiscoveryError as e:
            raise AppError.bad_request(_ERROR_CODES[e.code], str(e)) from None
        except UnsafeURLError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None

    async def prepare_new_provider(self, provider: LLMProvider, models: list[dict]) -> list[dict]:
        """For a provider about to be created: read its proxy, give each listed
        model its facts, and remember what the proxy listed."""
        result = await self.read_proxy(provider)
        listed = {d.model_id: d for d in result.models}
        prepared = []
        for model in models:
            d = listed.get(model.get("model_id"))
            if d is None or model.get("model_kind", "chat") == "decision":
                prepared.append(model)
                continue
            facts = model_fields(d)
            merged = {**model, **{k: v for k, v in facts.items() if v is not None and k not in ("name", "is_enabled", "config")}}
            merged["name"] = (model.get("name") or "").strip() or d.model_id
            merged["config"] = {**(model.get("config") or {}), **(facts["config"] or {})} or None
            prepared.append(merged)
        provider.additional_config = {**(provider.additional_config or {}), SEEN_KEY: sorted(listed)}
        return prepared

    @staticmethod
    async def _reread(db: AsyncSession, provider: LLMProvider) -> LLMProvider:
        """The provider as it is now, locked for this write. The proxy read
        takes seconds; switches and models may have changed meanwhile."""
        await db.execute(select(LLMProvider.id).where(LLMProvider.id == provider.id).with_for_update())
        return (await db.execute(
            select(LLMProvider).where(LLMProvider.id == provider.id).execution_options(populate_existing=True)
        )).unique().scalar_one()

    async def _default_model_ids(self, db: AsyncSession, organization: Organization, models: Sequence[LLMModel]) -> set[str]:
        """Models something starts on: the org default, small default or a group's default."""
        ids = {str(m.id) for m in models if m.is_default or m.is_small_default}
        groups = await self._llm._groups_defaulting_to(db, organization, [str(m.id) for m in models])
        for g in groups:
            ids.update(str(i) for i in (g.default_llm_model_id, g.small_default_llm_model_id) if i)
        return ids

    async def discover(self, db: AsyncSession, organization: Organization, current_user,
                       request: LiteLLMDiscoverRequest) -> LiteLLMDiscoverResponse:
        if request.provider_id:
            self._require_litellm(await self._llm._get_live_provider(db, organization, request.provider_id))
        provider, stored = await self._llm._effective_provider(
            db, organization, provider_type=LITELLM_PROVIDER_TYPE, name=request.name,
            credentials=request.credentials or {}, provider_id=request.provider_id,
        )
        result = await self.read_proxy(provider)

        live = {m.model_id: m for m in _live(stored)}
        seen = _seen(stored)
        defaults = await self._default_model_ids(db, organization, list(live.values()))

        def added(model: LLMModel) -> dict:
            return {"llm_model_id": str(model.id), "is_enabled": bool(model.is_enabled),
                    "is_default": str(model.id) in defaults}

        rows = []
        for d in result.models:
            model = live.get(d.model_id)
            config = model.config if model is not None else {"litellm": _meta(d)}
            rows.append(LiteLLMDiscoveredModel(
                model_id=d.model_id, providers=list(d.providers), underlying_model=d.underlying_model,
                context_window_tokens=d.context_window_tokens, max_output_tokens=d.max_output_tokens,
                input_cost_per_million_tokens_usd=d.input_cost_per_million_tokens_usd,
                output_cost_per_million_tokens_usd=d.output_cost_per_million_tokens_usd,
                supports_vision=d.supports_vision,
                reasoning=reasoning_info(d.model_id, config, LITELLM_PROVIDER_TYPE),
                status="added" if model is not None else ("available" if d.model_id in seen else "new"),
                **(added(model) if model is not None else {}),
            ))
        for model_id in missing_model_ids(stored, result) if stored is not None else []:
            model = live[model_id]
            meta = litellm_meta(model.config)
            rows.append(LiteLLMDiscoveredModel(
                model_id=model_id, providers=list(meta.get("providers") or []),
                underlying_model=meta.get("underlying_model"),
                context_window_tokens=model.context_window_tokens, max_output_tokens=model.max_output_tokens,
                input_cost_per_million_tokens_usd=model.input_cost_per_million_tokens_usd,
                output_cost_per_million_tokens_usd=model.output_cost_per_million_tokens_usd,
                supports_vision=model.supports_vision,
                reasoning=reasoning_info(model_id, model.config, LITELLM_PROVIDER_TYPE),
                status="missing", **added(model),
            ))
        return LiteLLMDiscoverResponse(
            source=result.source, models=sorted(rows, key=lambda r: r.model_id),
            default_context_window_tokens=DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW,
        )

    async def sync(self, db: AsyncSession, organization: Organization, current_user, provider_id: str,
                   request: LiteLLMSyncRequest) -> LiteLLMSyncResponse:
        provider = await self._llm._get_live_provider(db, organization, provider_id)
        self._require_litellm(provider)
        result = await self.read_proxy(provider)
        provider = await self._reread(db, provider)
        return await self.apply(
            db, organization, provider, result,
            add_model_ids=request.add_model_ids, remove_model_ids=request.remove_model_ids,
            actor_user_id=str(current_user.id),
        )

    async def set_auto_sync(self, db: AsyncSession, organization: Organization, current_user, provider_id: str,
                            settings: LiteLLMAutoSyncSettings) -> LLMProvider:
        provider = await self._llm._get_live_provider(db, organization, provider_id)
        self._require_litellm(provider)
        if settings.auto_sync:
            provider.additional_config = {
                **(provider.additional_config or {}),
                AUTO_SYNC_KEY: True, AUTO_ADD_KEY: settings.auto_add, AUTO_PRUNE_KEY: settings.auto_prune,
            }
        else:
            disable_auto_sync(provider)
        db.add(provider)
        await db.commit()
        await db.refresh(provider)
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id), action="llm_provider.litellm_auto_sync_updated",
                user_id=str(current_user.id), resource_type="llm_provider", resource_id=str(provider.id),
                details={"name": provider.name, "auto_sync": settings.auto_sync,
                         "auto_add": settings.auto_add, "auto_prune": settings.auto_prune},
            )
        except Exception:
            pass
        return provider

    async def run_auto_sync(self, db: AsyncSession, provider: LLMProvider) -> dict:
        """One provider's automatic sync. Returns the status it stored ({} when
        the switch is off). Never raises: a failure changes no model."""
        if not (provider.additional_config or {}).get(AUTO_SYNC_KEY):
            return {}
        provider_id = str(provider.id)
        try:
            return await self._auto_sync(db, provider)
        except Exception as exc:
            code = getattr(exc, "error_code", None) if isinstance(exc, AppError) else None
            if code not in {c.value for c in _ERROR_CODES.values()}:
                code = ErrorCode.LLM_LITELLM_SYNC_FAILED.value
                # The type only: a message may quote a URL or a key.
                logger.error("LiteLLM automatic sync failed: provider_id=%s, error=%s", provider_id, type(exc).__name__)
            return await self.store_failure(db, provider_id, code)

    @staticmethod
    async def store_failure(db: AsyncSession, provider_id: str, code: str) -> dict:
        """Record a failed run: the code, and the missing-count starts again."""
        status = _status(ok=False, error_code=code)
        try:
            await db.rollback()
            provider = await db.get(LLMProvider, provider_id, populate_existing=True)
            provider.additional_config = {
                **{k: v for k, v in (provider.additional_config or {}).items() if k != MISSING_STREAK_KEY},
                STATUS_KEY: status,
            }
            db.add(provider)
            await db.commit()
        except Exception as exc:
            logger.error("LiteLLM automatic sync status not stored: provider_id=%s, error=%s",
                         provider_id, type(exc).__name__)
        return status

    async def _auto_sync(self, db: AsyncSession, provider: LLMProvider) -> dict:
        organization = await db.get(Organization, provider.organization_id)
        result = await self.read_proxy(provider)
        provider = await self._reread(db, provider)
        config = provider.additional_config or {}
        if not config.get(AUTO_SYNC_KEY):
            return {}
        live = {m.model_id: m for m in _live(provider)}

        add, remove, streak, default_missing = [], [], {}, []
        if result.is_full:
            missing = missing_model_ids(provider, result)
            counted = config.get(MISSING_STREAK_KEY)
            counted = counted if isinstance(counted, dict) else {}
            streak = {i: int(counted.get(i) or 0) + 1 for i in missing}
            if config.get(AUTO_ADD_KEY):
                seen = _seen(provider)
                add = [d.model_id for d in result.models if d.model_id not in live and d.model_id not in seen]
            if config.get(AUTO_PRUNE_KEY):
                remove = [i for i in missing if streak[i] >= PRUNE_AFTER_MISSING_SYNCS]
            defaults = await self._default_model_ids(db, organization, [live[i] for i in missing])
            default_missing = [i for i in missing if str(live[i].id) in defaults]

        status: dict = {}

        def bookkeeping(outcome: LiteLLMSyncResponse) -> dict:
            status.update(_status(
                ok=True, source=result.source, proxy_model_count=len(result.models),
                added=outcome.added, removed=outcome.removed, default_missing=default_missing,
            ))
            return {MISSING_STREAK_KEY: {i: n for i, n in streak.items() if i not in outcome.removed},
                    STATUS_KEY: status}

        await self.apply(db, organization, provider, result, add_model_ids=add, remove_model_ids=remove,
                         actor_user_id=None, bookkeeping=bookkeeping)
        return status

    @staticmethod
    def _refresh(db: AsyncSession, model: LLMModel, d: DiscoveredModel) -> None:
        """Take the proxy's facts for an added model. A value the proxy does not
        report keeps the stored one, and an admin's own setting always stays."""
        if d.context_window_tokens is not None and model.context_window_tokens_override is None:
            model.context_window_tokens = d.context_window_tokens
        if d.max_output_tokens is not None:
            model.max_output_tokens = d.max_output_tokens
        if d.input_cost_per_million_tokens_usd is not None and model.input_cost_per_million_tokens_usd_override is None:
            model.input_cost_per_million_tokens_usd = d.input_cost_per_million_tokens_usd
        if d.output_cost_per_million_tokens_usd is not None and model.output_cost_per_million_tokens_usd_override is None:
            model.output_cost_per_million_tokens_usd = d.output_cost_per_million_tokens_usd
        if d.supports_vision is not None and model.supports_vision_override is None:
            model.supports_vision = d.supports_vision
        meta = {**litellm_meta(model.config), **_meta(d)}
        if d.underlying_known and d.underlying_model is None:
            # Its deployments now disagree (or name no model): the model it
            # used to front no longer decides its reasoning, caching or price.
            meta.pop("underlying_model", None)
        config = {k: v for k, v in (model.config or {}).items() if k != "litellm"}
        if meta:
            config["litellm"] = meta
        model.config = config or None
        db.add(model)

    async def apply(self, db: AsyncSession, organization: Organization, provider: LLMProvider,
                    result: DiscoveryResult, *, add_model_ids: Sequence[str], remove_model_ids: Sequence[str],
                    actor_user_id: Optional[str],
                    bookkeeping: Optional[Callable[[LiteLLMSyncResponse], dict]] = None) -> LiteLLMSyncResponse:
        """``actor_user_id`` None: nobody asked for this run (the automatic sync).
        ``bookkeeping`` returns provider settings to store in the same commit."""
        live = {m.model_id: m for m in _live(provider)}
        listed = {d.model_id: d for d in result.models}
        remove = sorted(set(remove_model_ids))
        if set(remove) - set(missing_model_ids(provider, result)):
            raise AppError.bad_request(
                ErrorCode.LLM_LITELLM_MODEL_STILL_ON_PROXY,
                "Only models that are no longer on the proxy can be removed here.",
            )
        provider_id, organization_id = str(provider.id), str(organization.id)

        refreshed = 0
        if result.source == "model_group_info":
            for model_id, model in live.items():
                if model_id in listed:
                    self._refresh(db, model, listed[model_id])
                    refreshed += 1

        defaults = await self._default_model_ids(db, organization, [live[i] for i in remove])
        removed, kept_defaults = [], []
        for model_id in remove:
            if str(live[model_id].id) in defaults:
                kept_defaults.append(model_id)
            else:
                self._llm._soft_delete_model(db, live[model_id])
                removed.append(model_id)

        to_add = [listed[i] for i in dict.fromkeys(add_model_ids) if i in listed and i not in live]
        outcome = LiteLLMSyncResponse(
            source=result.source, added=[d.model_id for d in to_add], removed=removed,
            kept_defaults=kept_defaults, refreshed=refreshed,
        )
        # What counts as "seen": a list an admin confirmed, or a full answer the
        # automatic sync decided on. An ids-only answer to the automatic sync
        # adds nothing, so it must not use up a model's "new".
        decided = actor_user_id is not None or result.is_full
        provider.additional_config = {
            **(provider.additional_config or {}),
            SEEN_KEY: sorted((_seen(provider) | (set(listed) if decided else set())) - set(removed)),
            **(bookkeeping(outcome) if bookkeeping else {}),
        }
        db.add(provider)
        if to_add:
            await self._llm._create_models(db, organization, provider, None, [model_fields(d) for d in to_add])
        else:
            await db.commit()

        logger.info(
            "LiteLLM provider synced: provider_id=%s, org_id=%s, source=%s, added=%d, removed=%d, refreshed=%d, by=%s",
            provider_id, organization_id, outcome.source, len(outcome.added), len(removed), refreshed,
            actor_user_id or AUTO_SYNC_ACTOR,
        )
        details = {"source": outcome.source, "added": outcome.added, "removed": removed,
                   "kept_defaults": kept_defaults, "refreshed": refreshed}
        if actor_user_id is None:
            if not (outcome.added or removed):
                return outcome
            details["actor"] = AUTO_SYNC_ACTOR
        try:
            await audit_service.log(
                db=db, organization_id=organization_id, action="llm_provider.litellm_synced",
                user_id=actor_user_id, resource_type="llm_provider", resource_id=provider_id,
                details=details, service_account=actor_user_id is None,
            )
        except Exception:
            pass
        return outcome


litellm_sync_service = LiteLLMSyncService()


async def sync_opted_in_providers() -> int:
    """Sync every enabled LiteLLM provider that has automatic sync on, each in
    its own session and under its own time limit. Returns how many were attempted."""
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        rows = (await db.execute(
            select(LLMProvider.id, LLMProvider.additional_config)
            .join(Organization, Organization.id == LLMProvider.organization_id)
            .where(
                LLMProvider.provider_type == LITELLM_PROVIDER_TYPE,
                LLMProvider.deleted_at.is_(None),
                LLMProvider.is_enabled.is_(True),
                Organization.deleted_at.is_(None),
            )
        )).all()
    provider_ids = [str(pid) for pid, config in rows if isinstance(config, dict) and config.get(AUTO_SYNC_KEY)]
    for provider_id in provider_ids:
        try:
            async with async_session_maker() as db:
                provider = await db.get(LLMProvider, provider_id)
                if provider is None:
                    continue
                try:
                    await asyncio.wait_for(litellm_sync_service.run_auto_sync(db, provider),
                                           timeout=AUTO_SYNC_PROVIDER_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    await litellm_sync_service.store_failure(db, provider_id, ErrorCode.LLM_LITELLM_UNREACHABLE.value)
        except Exception as exc:  # noqa: BLE001 — one provider's failure must not stop the others
            logger.error("LiteLLM automatic sync failed: provider_id=%s, error=%s", provider_id, type(exc).__name__)
    return len(provider_ids)


async def scheduled_litellm_auto_sync() -> int:
    """The hourly job. It fires in every worker (shared job store), so it
    claims the run first: only one worker syncs."""
    from app.core import scheduler

    try:
        if not await asyncio.to_thread(scheduler.claim_scheduled_run, AUTO_SYNC_JOB_ID):
            return 0
        return await sync_opted_in_providers()
    except Exception as exc:  # noqa: BLE001 — a job must not raise into the scheduler
        logger.error("LiteLLM automatic sync job failed: error=%s", type(exc).__name__)
        return 0


def register_auto_sync_job(scheduler) -> None:
    scheduler.add_job(
        scheduled_litellm_auto_sync,
        trigger="interval",
        hours=AUTO_SYNC_INTERVAL_HOURS,
        id=AUTO_SYNC_JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=600,
    )
