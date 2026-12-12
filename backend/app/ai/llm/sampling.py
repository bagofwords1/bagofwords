"""Recommended sampling defaults for open-weight model families.

BOW sends no sampling parameters unless an admin sets a temperature, so an
OpenAI-compatible endpoint uses whatever its server defaults to — often not
what the model was tuned for (a vLLM server started without the model's
generation config samples at its own defaults, and gateways differ). The
model publishers state the settings their models are meant to run with:

* Gemma 4 — temperature 1.0, top_p 0.95, top_k 64 (Google, Gemma 4 model card)
* gpt-oss — temperature 1.0, top_p 1.0 (OpenAI, gpt-oss model card)
* Nemotron 3.5 Super — temperature 1.0, top_p 0.95 (NVIDIA, model card)

They are applied only to the agent's tool-streaming requests
(``inference_stream_v2``), never to one-shot calls such as titles or judges,
and only where the request sets none of these itself: an admin's temperature
(model or provider setting) and the admin's raw request fields always win. ``top_k`` is not part of the OpenAI API; it goes in the
request body as an extension (vLLM and SGLang read it) and is dropped, for
the rest of the client's life, if the endpoint rejects it.

Matched on the model's capability id (the admin's "behaves like" model or
the model a LiteLLM alias fronts, else the model id), after any gateway
namespace: ``google/gemma-4-31B-it`` is Gemma 4. Claude and OpenAI's own
models never match.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

EXTRA_BODY_KEYS = ("top_k",)

_FAMILIES: Tuple[Tuple[re.Pattern, Dict[str, float]], ...] = (
    (re.compile(r"^gemma[-_ ]?4(?![\d.])"), {"temperature": 1.0, "top_p": 0.95, "top_k": 64}),
    (re.compile(r"^gpt-oss(?:$|[-_:])"), {"temperature": 1.0, "top_p": 1.0}),
    (re.compile(r"^(?:nvidia-)?nemotron[-_ ]?3\.5[-_ ]?super"), {"temperature": 1.0, "top_p": 0.95}),
)


def _family_key(model_id: Optional[str]) -> str:
    return (model_id or "").strip().lower().rsplit("/", 1)[-1]


def sampling_defaults(model_id: Optional[str]) -> Dict[str, float]:
    """The publisher's recommended sampling for this model's family, else {}."""
    key = _family_key(model_id)
    for pattern, params in _FAMILIES:
        if pattern.search(key):
            return dict(params)
    return {}


def apply_sampling_defaults(
    request_kwargs: Dict[str, Any],
    model_id: Optional[str],
    *,
    configured_temperature: Optional[float] = None,
    drop: Tuple[str, ...] = (),
) -> list:
    """Fill in the family defaults the request does not already set. In place.

    ``configured_temperature`` is the admin's temperature, if any: when set,
    the request's temperature is the admin's business (a reasoning model may
    have had it removed on purpose), so no default temperature is added.
    ``drop`` names parameters the endpoint has rejected before. Returns the
    names applied.
    """
    applied = []
    extra = request_kwargs.get("extra_body") or {}
    for name, value in sampling_defaults(model_id).items():
        if name in drop or name in request_kwargs or name in extra:
            continue
        if name == "temperature" and configured_temperature is not None:
            continue
        if name in EXTRA_BODY_KEYS:
            extra = {**extra, name: value}
            request_kwargs["extra_body"] = extra
        else:
            request_kwargs[name] = value
        applied.append(name)
    return applied


def rejected_extension(exc: Exception, applied: list) -> Optional[str]:
    """The applied body extension (``top_k``) an endpoint's 4xx names, if any."""
    status = getattr(exc, "status_code", None)
    if status is not None and not (400 <= int(status) < 500):
        return None
    text = str(exc).lower()
    for name in EXTRA_BODY_KEYS:
        if name in applied and name in text:
            return name
    return None


def without_extension(request_kwargs: Dict[str, Any], name: str) -> Dict[str, Any]:
    retry = dict(request_kwargs)
    extra = {k: v for k, v in (retry.get("extra_body") or {}).items() if k != name}
    if extra:
        retry["extra_body"] = extra
    else:
        retry.pop("extra_body", None)
    return retry
