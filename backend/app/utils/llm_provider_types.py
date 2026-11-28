"""LLM provider types that share a behaviour, in one place.

No imports from ``app``: models, schemas and services all read this.
"""
from typing import Optional

LITELLM_PROVIDER_TYPE = "litellm"
OPENAI_COMPATIBLE_PROVIDER_TYPES: tuple[str, ...] = ("custom", LITELLM_PROVIDER_TYPE)


def is_openai_compatible(provider_type: Optional[str]) -> bool:
    """An admin-supplied endpoint that speaks the OpenAI API, whatever models sit behind it."""
    return (provider_type or "").strip().lower() in OPENAI_COMPATIBLE_PROVIDER_TYPES
