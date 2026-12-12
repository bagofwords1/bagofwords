"""Per-request image limits for models that accept only a few images.

Self-hosted endpoints (vLLM ``--limit-mm-per-prompt``) reject a request that
carries more images than they were started with — a whole agent turn used to
die on ``400: At most 1 image(s) may be provided in one prompt`` as soon as a
second render screenshot joined the request.

Two sources give a model's limit, and the smaller one wins:

* ``LLMModel.config["max_images_per_request"]`` — set by an admin on the model
  card (absent / invalid = no extra limit);
* the limit learned from such a 400 in this process (``remember_image_limit``),
  keyed by the provider model id, so later requests are capped up front.

The agent applies the limit through its image retention rule
(``app.ai.context.transcript.image_cap_plan``), which knows user uploads from
tool screenshots. The OpenAI-compatible client applies it again as a safety
net on the final request (``cap_openai_images``), newest images first.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)

CONFIG_KEY = "max_images_per_request"

# vLLM wording has changed between releases; accept the variants seen so far:
#   "At most 1 image(s) may be provided in one prompt."
#   "At most 2 images may be provided in one request."
#   "You set `image=1` (or defaulted to 1) in `--limit-mm-per-prompt`, but passed 2 items ..."
_LIMIT_PATTERNS = (
    re.compile(r"at\s+most\s+(\d+)\s+image(?:\(s\)|s)?\s+(?:may|can)\s+be\s+provided", re.IGNORECASE),
    re.compile(r"image\s*=\s*(\d+)\W[^\n]*?limit[-_]mm[-_]per[-_]prompt", re.IGNORECASE),
)

_learned: dict[str, int] = {}
_lock = threading.Lock()


def omitted_image_marker(limit: int) -> str:
    return f"[earlier image omitted: this model accepts at most {limit} per request]"


def parse_image_limit(value: Any) -> Optional[int]:
    """A positive int, or None for anything else (absent, 0, negative, text, bool)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            return None
        value = int(value)
    if not isinstance(value, int) or value <= 0:
        return None
    return value


def configured_image_limit(model: Any) -> Optional[int]:
    """The admin-set limit on an ``LLMModel`` (None = no extra limit)."""
    config = getattr(model, "config", None)
    if not isinstance(config, dict):
        return None
    return parse_image_limit(config.get(CONFIG_KEY))


def learned_image_limit(model_id: Optional[str]) -> Optional[int]:
    if not model_id:
        return None
    with _lock:
        return _learned.get(model_id)


def remember_image_limit(model_id: Optional[str], limit: int) -> None:
    if not model_id or limit <= 0:
        return
    with _lock:
        previous = _learned.get(model_id)
        if previous is not None and previous <= limit:
            return
        _learned[model_id] = limit
    logger.info("model=%s: endpoint accepts at most %d image(s) per request; capping from now on", model_id, limit)


def reset_learned_image_limits() -> None:
    """Forget every learned limit (tests)."""
    with _lock:
        _learned.clear()


def min_limit(*limits: Optional[int]) -> Optional[int]:
    present = [n for n in limits if n is not None]
    return min(present) if present else None


def effective_image_limit(model: Any) -> Optional[int]:
    """min(config value, learned value) for an ``LLMModel``; None = no extra limit."""
    return min_limit(
        configured_image_limit(model),
        learned_image_limit(getattr(model, "model_id", None)),
    )


def image_limit_from_error(exc: BaseException) -> Optional[int]:
    """N from a 400 that says the request carried too many images, else None."""
    if getattr(exc, "status_code", None) != 400:
        return None
    texts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        texts.append(str(body))
    for text in texts:
        for pattern in _LIMIT_PATTERNS:
            match = pattern.search(text)
            if match:
                limit = int(match.group(1))
                return limit if limit > 0 else None
    return None


def _is_image_part(part: Any) -> bool:
    return isinstance(part, dict) and part.get("type") in ("image_url", "image")


def count_openai_images(messages: list) -> int:
    return sum(
        1
        for msg in messages
        if isinstance(msg.get("content"), list)
        for part in msg["content"]
        if _is_image_part(part)
    )


def cap_openai_images(messages: list, limit: Optional[int]) -> int:
    """Keep the newest ``limit`` images of a Chat Completions request, in place.

    Older images become a short text marker so the model knows a picture was
    there. Returns how many images were removed.
    """
    if not limit or count_openai_images(messages) <= limit:
        return 0
    kept = 0
    removed = 0
    for msg in reversed(messages):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        new_content = []
        for part in reversed(content):
            if _is_image_part(part):
                if kept < limit:
                    kept += 1
                else:
                    removed += 1
                    marker = {"type": "text", "text": omitted_image_marker(limit)}
                    if "cache_control" in part:
                        marker["cache_control"] = part["cache_control"]
                    part = marker
            new_content.append(part)
        new_content.reverse()
        msg["content"] = new_content
    return removed
