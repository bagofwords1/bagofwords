"""LLM provider types that share a behaviour, in one place.

No imports from ``app``: models, schemas and services all read this.
"""
from typing import Optional

LITELLM_PROVIDER_TYPE = "litellm"
# Bookkeeping kept in a LiteLLM provider's additional_config; never sent to a client.
LITELLM_SEEN_KEY = "litellm_seen_model_ids"
LITELLM_MISSING_STREAK_KEY = "litellm_missing_streak"
LITELLM_INTERNAL_CONFIG_KEYS = (LITELLM_SEEN_KEY, LITELLM_MISSING_STREAK_KEY)
OPENAI_COMPATIBLE_PROVIDER_TYPES: tuple[str, ...] = ("custom", LITELLM_PROVIDER_TYPE)


def is_openai_compatible(provider_type: Optional[str]) -> bool:
    """An admin-supplied endpoint that speaks the OpenAI API, whatever models sit behind it."""
    return (provider_type or "").strip().lower() in OPENAI_COMPATIBLE_PROVIDER_TYPES
