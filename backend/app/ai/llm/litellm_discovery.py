"""Read the models a LiteLLM proxy serves.

Shapes follow LiteLLM 1.111.0. Every field is optional there, so a missing or
malformed field is dropped and the model is still listed.
"""
import json
import math
import re
from dataclasses import dataclass, replace
from typing import Literal, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.ai.llm.reasoning import _capability_key
from app.core.url_safety import UnsafeURLError, check_admin_url

KNOWN_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MAX_DISCOVERED_MODELS = 2000
MAX_MODEL_ID_LENGTH = 255
DISCOVERY_TIMEOUT_SECONDS = 15.0
MAX_DISCOVERY_BYTES = 5_000_000
_CHAT_MODES = ("chat", None)
_VERSION_SUFFIX = re.compile(r"(-v\d+(:\d+)?|-\d{8}|-\d{4}-\d{2}-\d{2})$")

_MESSAGES = {
    "unauthorized": "The LiteLLM proxy refused the API key.",
    "unreachable": "The LiteLLM proxy could not be reached.",
    "bad_response": "The LiteLLM proxy returned something that is not a model list.",
}


class LiteLLMDiscoveryError(Exception):
    def __init__(self, code: Literal["unauthorized", "unreachable", "bad_response"]):
        self.code = code
        super().__init__(_MESSAGES[code])


@dataclass(frozen=True)
class DiscoveredModel:
    model_id: str
    providers: tuple[str, ...] = ()
    underlying_model: Optional[str] = None
    context_window_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_cost_per_million_tokens_usd: Optional[float] = None
    output_cost_per_million_tokens_usd: Optional[float] = None
    supports_vision: Optional[bool] = None
    supports_reasoning: Optional[bool] = None
    supported_reasoning_efforts: Optional[tuple[str, ...]] = None
    # ``/model/info`` listed this model's deployments, so a None
    # ``underlying_model`` means they disagree, not that nobody said.
    underlying_known: bool = False


@dataclass(frozen=True)
class DiscoveryResult:
    """``models``: the chat models an admin can add. ``listed_ids``: every id the
    proxy listed, whatever its mode, wildcard routes ("anthropic/*") included."""
    source: Literal["model_group_info", "models"]
    models: tuple[DiscoveredModel, ...]
    listed_ids: frozenset[str] = frozenset()

    @property
    def is_full(self) -> bool:
        """Only this kind of answer can say that a model left the proxy."""
        return self.source == "model_group_info" and bool(self.listed_ids)

    def lists(self, model_id: str) -> bool:
        return model_id in self.listed_ids or any(
            "*" in route and re.fullmatch(".*".join(map(re.escape, route.split("*"))), model_id)
            for route in self.listed_ids
        )


def _rows(payload: object) -> list:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise LiteLLMDiscoveryError("bad_response")
    return data


def _model_id(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= MAX_MODEL_ID_LENGTH else None


def _number(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _tokens(value: object) -> Optional[int]:
    number = _number(value)
    return int(number) if number and number <= 2_147_483_647 else None


def _flag(value: object) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _prices(row: dict) -> tuple[Optional[float], Optional[float]]:
    per_token = (_number(row.get("input_cost_per_token")), _number(row.get("output_cost_per_token")))
    if not any(per_token):
        return None, None
    return tuple(None if cost is None else round(cost * 1_000_000, 6) for cost in per_token)


def _efforts(value: object) -> Optional[tuple[str, ...]]:
    if not isinstance(value, list):
        return None
    listed = {str(e).lower() for e in value if isinstance(e, str)}
    return tuple(e for e in KNOWN_EFFORTS if e in listed) or None


def parse_listed_ids(payload: object, id_field: str) -> frozenset[str]:
    ids = (_model_id(row.get(id_field)) for row in _rows(payload) if isinstance(row, dict))
    return frozenset(i for i in ids if i)


def _unique_sorted(models: list[DiscoveredModel]) -> list[DiscoveredModel]:
    first: dict[str, DiscoveredModel] = {}
    for model in models:
        if "*" not in model.model_id:
            first.setdefault(model.model_id, model)
    return sorted(first.values(), key=lambda m: m.model_id)[:MAX_DISCOVERED_MODELS]


def parse_model_group_info(payload: object) -> list[DiscoveredModel]:
    """``GET /model_group/info``: one row per callable chat model, with its facts."""
    models = []
    for row in _rows(payload):
        if not isinstance(row, dict) or row.get("mode") not in _CHAT_MODES:
            continue
        model_id = _model_id(row.get("model_group"))
        if not model_id:
            continue
        providers = row.get("providers")
        input_price, output_price = _prices(row)
        models.append(DiscoveredModel(
            model_id=model_id,
            providers=tuple(p for p in providers if isinstance(p, str) and p) if isinstance(providers, list) else (),
            context_window_tokens=_tokens(row.get("max_input_tokens")),
            max_output_tokens=_tokens(row.get("max_output_tokens")),
            input_cost_per_million_tokens_usd=input_price,
            output_cost_per_million_tokens_usd=output_price,
            supports_vision=_flag(row.get("supports_vision")),
            supports_reasoning=_flag(row.get("supports_reasoning")),
            supported_reasoning_efforts=_efforts(row.get("supported_reasoning_efforts")),
        ))
    return _unique_sorted(models)


def _same_model_key(model: str) -> str:
    """A model's name without its snapshot date and version, which vendors
    spell differently ("…-20250929-v1:0" on Bedrock, "…@20250929" on Vertex)."""
    key = _capability_key(model)
    while True:
        shorter = _VERSION_SUFFIX.sub("", key)
        if shorter == key:
            return key
        key = shorter


def parse_underlying_models(payload: object) -> dict[str, Optional[str]]:
    """``GET /model/info``: the model behind each name, when its deployments agree.

    Reads ``model_name`` and ``litellm_params.model`` only.
    """
    deployments: dict[str, list[Optional[str]]] = {}
    for row in _rows(payload):
        if not isinstance(row, dict):
            continue
        name = _model_id(row.get("model_name"))
        if not name:
            continue
        params = row.get("litellm_params")
        model = params.get("model") if isinstance(params, dict) else None
        deployments.setdefault(name, []).append(model.strip() if isinstance(model, str) and model.strip() else None)
    underlying: dict[str, Optional[str]] = {}
    for name, models in deployments.items():
        agree = all(models) and len({_same_model_key(m) for m in models}) == 1
        underlying[name] = models[0] if agree else None
    return underlying


def parse_models_list(payload: object) -> list[DiscoveredModel]:
    """``GET /v1/models``: ids only."""
    ids = (_model_id(row.get("id")) for row in _rows(payload) if isinstance(row, dict))
    return _unique_sorted([DiscoveredModel(model_id=i) for i in ids if i])


def with_underlying(models: list[DiscoveredModel], underlying: dict[str, Optional[str]]) -> list[DiscoveredModel]:
    return [replace(m, underlying_model=underlying.get(m.model_id), underlying_known=m.model_id in underlying)
            for m in models]


def proxy_root(base_url: str) -> str:
    """The proxy's own root: ``base_url`` without a trailing slash or a trailing ``/v1``."""
    parts = urlsplit(base_url.strip())
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _build_transport(verify_ssl: bool) -> httpx.AsyncBaseTransport:
    from app.core.egress import AsyncPinnedTransport, Policy
    from app.core.tls import shared_ssl_context

    return AsyncPinnedTransport(Policy.ADMIN, verify=shared_ssl_context() if verify_ssl else False)


_UNREADABLE = object()
_REFUSED = (401, 403)


async def _get(client: httpx.AsyncClient, url: str) -> tuple[int, object]:
    async with client.stream("GET", url) as response:
        if response.status_code != 200:
            return response.status_code, _UNREADABLE
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_DISCOVERY_BYTES:
                raise LiteLLMDiscoveryError("bad_response")
    try:
        return 200, json.loads(body)
    except ValueError:
        return 200, _UNREADABLE


async def _underlying(client: httpx.AsyncClient, root: str) -> dict[str, Optional[str]]:
    try:
        status, payload = await _get(client, f"{root}/model/info")
        return parse_underlying_models(payload) if status == 200 else {}
    except (LiteLLMDiscoveryError, httpx.HTTPError):
        return {}


async def _read(client: httpx.AsyncClient, root: str) -> DiscoveryResult:
    status, payload = await _get(client, f"{root}/model_group/info")
    if status in _REFUSED:
        raise LiteLLMDiscoveryError("unauthorized")
    if status == 200:
        try:
            models = parse_model_group_info(payload)
        except LiteLLMDiscoveryError:
            models = None
        if models is not None:
            return DiscoveryResult("model_group_info", tuple(with_underlying(models, await _underlying(client, root))),
                                   parse_listed_ids(payload, "model_group"))
    status, payload = await _get(client, f"{root}/v1/models")
    if status in _REFUSED:
        raise LiteLLMDiscoveryError("unauthorized")
    if status != 200:
        raise LiteLLMDiscoveryError("bad_response")
    return DiscoveryResult("models", tuple(parse_models_list(payload)), parse_listed_ids(payload, "id"))


async def discover(base_url: str, api_key: Optional[str], *, verify_ssl: bool = True,
                   headers: Optional[dict[str, str]] = None) -> DiscoveryResult:
    """List the proxy's chat models: ``/model_group/info`` (+ ``/model/info``), else ``/v1/models``.

    Failures carry a code and a fixed sentence, never the URL, the key or the proxy's reply.
    """
    headers = headers or {}
    if not all(str(text).isascii() for text in (api_key or "", *headers.keys(), *headers.values())):
        # An HTTP header cannot carry it, so the proxy could never accept it.
        raise LiteLLMDiscoveryError("unauthorized")
    request_headers = httpx.Headers({"Authorization": f"Bearer {api_key}"} if api_key else {})
    request_headers.update(headers)
    try:
        check_admin_url(base_url)
        async with httpx.AsyncClient(transport=_build_transport(verify_ssl), headers=request_headers,
                                     timeout=DISCOVERY_TIMEOUT_SECONDS) as client:
            return await _read(client, proxy_root(base_url))
    except UnsafeURLError:
        raise
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise LiteLLMDiscoveryError("unreachable") from None
