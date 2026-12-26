"""Voice messages become text the agent can read.

An organization can do this when it has an enabled transcription model
(``model_kind == "transcription"``) on an enabled provider. Which one is used
is the organization's ``whatsapp_voice_model_id`` setting, chosen in the
WhatsApp settings: a model, "off", or unset for an automatic choice.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.llm_model import LLM_MODEL_DETAILS, TRANSCRIPTION_KIND, LLMModel
from app.models.llm_provider import LLMProvider
from app.settings.logging_config import get_logger

logger = get_logger(__name__)

VOICE_MODEL_SETTING = "whatsapp_voice_model_id"
VOICE_OFF = "off"

# File extensions each provider's speech-to-text API reads, of the formats
# WhatsApp sends audio in (OGG/Opus voice messages; MP3, M4A, AAC and AMR
# files). Azure MAI-Transcribe refuses M4A and AAC; neither reads AMR.
AUDIO_EXTENSIONS_BY_PROVIDER = {
    "openai": frozenset({"ogg", "mp3", "m4a"}),
    "azure": frozenset({"ogg", "mp3"}),
}

# Transcription models an admin can add by hand, offered in the Add Model
# dialog. They are not in the catalog on purpose: Azure Speech is not on every
# Azure resource or region, so the admin adds the model (and it is tested)
# rather than every Azure provider being handed one that may not answer.
# Prices are per minute of audio.
MODEL_SUGGESTIONS = {
    "azure": [
        # $0.54 per audio hour: prices.azure.com/api/retail/prices, meter
        # "MAI-Transcribe-2 AzSp Audio" (read 2026-12-22).
        {"model_id": "mai-transcribe-2", "name": "MAI Transcribe 2", "price_per_minute_usd": 0.009},
        # Preview, no published price.
        {"model_id": "mai-transcribe-2.5", "name": "MAI Transcribe 2.5", "price_per_minute_usd": None},
    ],
    "openai": [
        {"model_id": m["model_id"], "name": m["name"],
         "price_per_minute_usd": round(m["input_cost_per_million_tokens_usd"] * 60 / 1_000_000, 6)}
        for m in LLM_MODEL_DETAILS
        if m.get("model_kind") == TRANSCRIPTION_KIND and m["provider_type"] == "openai"
    ],
}
TRANSCRIPTION_PROVIDER_TYPES = frozenset(AUDIO_EXTENSIONS_BY_PROVIDER)

_CATALOG_ORDER = [m["model_id"] for m in LLM_MODEL_DETAILS if m.get("model_kind") == TRANSCRIPTION_KIND]
_SAMPLE = Path(__file__).resolve().parent / "assets" / "voice_test.ogg"


def readable_extensions(model: LLMModel) -> frozenset:
    """The audio file extensions ``model``'s provider can transcribe."""
    provider_type = getattr(getattr(model, "provider", None), "provider_type", None)
    return AUDIO_EXTENSIONS_BY_PROVIDER.get(provider_type, frozenset())


async def enabled_transcription_models(db: AsyncSession, organization_id: str) -> list[LLMModel]:
    """The organization's usable transcription models, in the order the
    automatic choice prefers them: the provider of the default chat model
    first (audio then goes where the organization's prompts already go), then
    catalog order, then by model id."""
    result = await db.execute(
        select(LLMModel)
        .join(LLMProvider, LLMModel.provider_id == LLMProvider.id)
        .options(selectinload(LLMModel.provider))
        .filter(
            LLMModel.organization_id == str(organization_id),
            LLMModel.model_kind == TRANSCRIPTION_KIND,
            LLMModel.is_enabled == True,  # noqa: E712
            LLMModel.deleted_at == None,  # noqa: E711
            LLMProvider.is_enabled == True,  # noqa: E712
            LLMProvider.deleted_at == None,  # noqa: E711
        )
    )
    models = list(result.unique().scalars().all())
    if len(models) < 2:
        return models
    default_provider_id = (await db.execute(
        select(LLMModel.provider_id).filter(
            LLMModel.organization_id == str(organization_id),
            LLMModel.is_default == True,  # noqa: E712
            LLMModel.is_enabled == True,  # noqa: E712
            LLMModel.deleted_at == None,  # noqa: E711
        )
    )).scalars().first()
    rank = {model_id: i for i, model_id in enumerate(_CATALOG_ORDER)}
    return sorted(models, key=lambda m: (
        0 if default_provider_id and m.provider_id == default_provider_id else 1,
        rank.get(m.model_id, len(rank)), m.model_id or "", str(m.id),
    ))


async def voice_setting(db: AsyncSession, organization_id: str) -> Optional[str]:
    """The stored choice: a model's id, ``"off"``, or None for automatic."""
    from app.models.organization_settings import OrganizationSettings

    settings = (await db.execute(
        select(OrganizationSettings).filter(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    value = (settings.config or {}).get(VOICE_MODEL_SETTING) if settings else None
    if isinstance(value, dict):  # tolerate FeatureConfig-shaped storage
        value = value.get("value")
    return value if isinstance(value, str) and value else None


def choose(setting: Optional[str], models: list[LLMModel]) -> Optional[LLMModel]:
    """The model ``setting`` selects out of ``models`` (already in automatic
    order). A chosen model that is no longer usable selects nothing: the
    admin picked where audio goes, and it is not sent somewhere else."""
    if setting == VOICE_OFF:
        return None
    if setting:
        return next((m for m in models if str(m.id) == setting), None)
    return models[0] if models else None


async def find_transcription_model(db: AsyncSession, organization_id: str) -> Optional[LLMModel]:
    """The model that transcribes the organization's voice messages, or None
    when voice is off or no usable model is chosen."""
    setting = await voice_setting(db, organization_id)
    if setting == VOICE_OFF:
        return None
    return choose(setting, await enabled_transcription_models(db, organization_id))


async def transcribe(model: LLMModel, audio: bytes, filename: str, *, usage_scope: str) -> Optional[str]:
    """What was said in ``audio``, or None when it could not be transcribed
    (provider error, or nothing audible)."""
    from app.ai.llm import LLM
    from app.dependencies import async_session_maker

    try:
        llm = LLM(model, usage_session_maker=async_session_maker)
        result = await llm.transcribe(audio, filename=filename, usage_scope=usage_scope)
    except Exception as e:
        logger.warning("Voice transcription failed (model=%s): %s", model.model_id, e)
        return None
    return result.text or None


async def test_model(model: LLMModel) -> dict:
    """Transcribe the bundled sample with ``model``: ``{success, transcript,
    message}``. Nothing is recorded as usage. A model row that is not saved
    yet works too, as long as its provider is attached."""
    from app.ai.llm import LLM

    try:
        llm = LLM(model)
        result = await llm.transcribe(_SAMPLE.read_bytes(), filename=_SAMPLE.name, should_record=False)
    except Exception as e:
        cause = e.__cause__ or e
        logger.info("Transcription test failed (model=%s): %s", getattr(model, "model_id", None), cause)
        return {"success": False, "transcript": None, "message": _explain(cause)}
    if not result.text:
        return {"success": False, "transcript": None,
                "message": "The model answered but returned no text for the test recording."}
    return {"success": True, "transcript": result.text, "message": "Transcription works."}


async def test_unsaved(provider: LLMProvider, model_id: str) -> dict:
    """``test_model`` for a model id that has no row yet on ``provider``."""
    from types import SimpleNamespace

    return await test_model(SimpleNamespace(
        model_id=model_id, model_kind=TRANSCRIPTION_KIND, provider=provider, config=None,
        organization_id=provider.organization_id,
    ))


def _explain(error: BaseException) -> str:
    """Why a test failed, in words an admin can act on."""
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    code = (getattr(error, "code", None) or "")
    detail = str(error)
    if isinstance(error, NotImplementedError):
        return "This provider has no speech-to-text API here. Use an OpenAI or Azure provider."
    if status in (401, 403):
        return f"The provider rejected the credentials ({status}). Check the API key and that it may use speech-to-text."
    if status == 404:
        return ("The provider has no speech-to-text service at this endpoint (404). "
                "On Azure, the resource must have Azure Speech in a region that offers this model.")
    if status == 400 and ("model" in detail.lower() or code == "InvalidRequest"):
        return f"The provider does not know this model id. {detail}"
    if status == 429:
        return "The provider is rate limiting requests (429). Try again in a moment."
    return detail[:400]
