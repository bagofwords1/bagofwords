"""Voice messages become text the agent can read.

An organization can do this when it has an enabled transcription model
(``model_kind == "transcription"``) on an enabled provider. Turning that
model off turns voice messages off.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.llm_model import LLM_MODEL_DETAILS, TRANSCRIPTION_KIND, LLMModel
from app.models.llm_provider import LLMProvider
from app.settings.logging_config import get_logger

logger = get_logger(__name__)

_CATALOG_ORDER = [m["model_id"] for m in LLM_MODEL_DETAILS if m.get("model_kind") == TRANSCRIPTION_KIND]


async def find_transcription_model(db: AsyncSession, organization_id: str) -> Optional[LLMModel]:
    """The organization's transcription model, or None when it has none.

    Deterministic: catalog models first, in catalog order, then by model id.
    """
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
    if not models:
        return None
    rank = {model_id: i for i, model_id in enumerate(_CATALOG_ORDER)}
    return min(models, key=lambda m: (rank.get(m.model_id, len(rank)), m.model_id or ""))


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
