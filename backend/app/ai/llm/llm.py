import asyncio
import dataclasses
import math
import os
import random
import re
import time
import types
from typing import Any, AsyncGenerator, Optional, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .clients.openai_client import OpenAi
from .clients.openai_responses_client import OpenAIResponsesClient
from .clients.google_client import Google
from .clients.anthropic_client import Anthropic
from .clients.azure_client import AzureClient, DEFAULT_API_VERSION as AZURE_DEFAULT_API_VERSION
from .clients.azure_speech_client import AzureSpeechClient
from .clients.bedrock_client import BedrockClient
from .clients import vertex_auth
from .types import (
    ImageInput,
    ImageOutput,
    Transcription,
    LLMResponse,
    LLMUsage,
    Message,
    ToolSpec,
    TextDeltaEvent,
    UsageEvent,
    ReasoningCompleteEvent,
    ReasoningDeltaEvent,
    ToolUseCompleteEvent,
    ToolUseInputDeltaEvent,
    WebSearchCompleteEvent,
    WebSearchStartEvent,
)
from app.ai.utils.token_counter import count_tokens, estimate_tokens_fast
from app.ai.llm import trace as llm_trace
from app.core.url_safety import check_admin_url
from app.ai.llm.pii.loader import load_redactor_for_call
from app.ai.llm.pricing import is_anthropic_model_id as _is_anthropic_model_id
from app.ai.llm.pii.redactor import PiiRedactor, PiiPromptBlockedError
from app.ai.llm.pii.context import strip_markers
from app.ai.llm.pii.vault import MODEL_HINT, PiiVault, StreamRestorer, vault_for
from app.models.llm_model import LLMModel
from app.ai.llm.usage_attribution import get_usage_attribution
from app.ai.llm.header_injection import identity_header_resolver, static_provider_headers
from app.utils.llm_provider_types import LITELLM_PROVIDER_TYPE, is_openai_compatible
from app.ai.llm.reasoning import (
    capability_model_id, litellm_meta, needs_responses_for_tools, reasoning_mode, reasoning_params, _effort_to_thinking_config,
)
from app.services.llm_usage_recorder import LLMUsageRecorderService
from app.services.usage_policy_service import UsageLimitContext
from app.settings.logging_config import get_logger
from app.core.otel import get_tracer
from opentelemetry.trace import StatusCode
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)
tracer = get_tracer(__name__)

# Shared reference to the app's main asyncio loop. Populated lazily the
# first time _schedule_usage_record runs from an async context, so that
# later calls from worker threads (e.g. asyncio.to_thread(llm.inference))
# can still schedule usage recording via run_coroutine_threadsafe.
_MAIN_LOOP: Optional[asyncio.AbstractEventLoop] = None


def bind_usage_loop(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Remember the app's event loop for usage recording.

    ``LLM.inference`` is sync and usually runs in a worker thread
    (``asyncio.to_thread``); it schedules its usage write onto ``_MAIN_LOOP``,
    which is otherwise only captured by an earlier *async* LLM call. Call this
    from async code before off-loading when the sync call may be the first LLM
    call in the process (e.g. a scheduler job right after a restart), or its
    usage record is silently dropped."""
    global _MAIN_LOOP
    _MAIN_LOOP = loop or asyncio.get_running_loop()

# Strong references to in-flight usage-record tasks. asyncio only keeps a weak
# reference to tasks created via loop.create_task(), so a fire-and-forget task
# can be garbage-collected mid-execution before its DB commit lands — silently
# dropping the usage record. Holding a reference here until the task completes
# closes that gap. This adds no latency: the tasks still run in the background,
# off the response path. The set is bounded by in-flight count and self-drains.
_PENDING_RECORD_TASKS: set = set()

# Bounded retry for transient provider failures. Deliberately small: the
# agent-level planner retries and the EE fallback chain sit above this, so the
# façade only smooths over blips — it must not mask a real outage from them.
_MAX_SYNC_RETRIES = 2
_MAX_STREAM_RETRIES = 1
# 'quota' is deliberately absent: an exhausted allowance or empty credit
# balance is not transient, so retrying it only adds backoff latency to a call
# that cannot succeed. It goes straight up to the fallback chain instead.
_RETRYABLE_CODES = ("rate_limit", "network", "provider_error")


def _is_transient_llm_error(exc: BaseException, *, provider: str, model: Optional[str]) -> bool:
    try:
        from .errors import classify
        return classify(exc, provider=provider, model=model).code in _RETRYABLE_CODES
    except Exception:
        return False


def _parse_temperature(raw) -> Optional[float]:
    """Sampling temperature from provider additional_config, or None.

    None means "don't send the parameter" — the only universally safe default
    for OpenAI-compatible endpoints. Values outside [0, 2] (the OpenAI API's
    accepted range) are treated as unset rather than forwarded to fail.
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= value <= 2.0):
        return None
    return value


# Public Azure AI Foundry resources are always on this host suffix.
_AZURE_FOUNDRY_HOST_SUFFIX = ".services.ai.azure.com"


async def _restore_text_stream(stream, vault):
    """Text chunks with placeholders restored (a placeholder split across two
    chunks is held until complete). Passes through untouched without a vault."""
    if vault is None:
        async for chunk in stream:
            yield chunk
        return
    restorer = StreamRestorer(vault)
    async for chunk in stream:
        if isinstance(chunk, str):
            chunk = restorer.feed(chunk)
            if not chunk:
                continue
        yield chunk
    tail = restorer.flush()
    if tail:
        yield tail


async def _restore_event_stream(stream, vault):
    """Stream events with placeholders restored in everything the model wrote:
    text, reasoning, tool arguments (streamed JSON and the final dict) and web
    search queries. One place, so every provider client is covered."""
    if vault is None:
        async for evt in stream:
            yield evt
        return
    text = StreamRestorer(vault)
    reasoning = StreamRestorer(vault)
    tool_json: dict = {}

    def _flush_text():
        tail = text.flush()
        return TextDeltaEvent(text=tail) if tail else None

    def _flush_reasoning():
        tail = reasoning.flush()
        return ReasoningDeltaEvent(text=tail) if tail else None

    async for evt in stream:
        if isinstance(evt, TextDeltaEvent):
            pending = _flush_reasoning()
            if pending:
                yield pending
            out = text.feed(evt.text)
            if out:
                yield dataclasses.replace(evt, text=out)
            continue
        if isinstance(evt, ReasoningDeltaEvent):
            out = reasoning.feed(evt.text)
            if out:
                yield dataclasses.replace(evt, text=out)
            continue
        # Any other event ends the current run of text / reasoning.
        for pending in (_flush_reasoning(), _flush_text()):
            if pending:
                yield pending
        if isinstance(evt, ReasoningCompleteEvent):
            yield dataclasses.replace(evt, text=vault.restore(evt.text))
        elif isinstance(evt, ToolUseInputDeltaEvent):
            restorer = tool_json.setdefault(evt.id, StreamRestorer(vault, json_fragment=True))
            out = restorer.feed(evt.partial_json)
            if out:
                yield dataclasses.replace(evt, partial_json=out)
        elif isinstance(evt, ToolUseCompleteEvent):
            restorer = tool_json.pop(evt.id, None)
            if restorer is not None:
                tail = restorer.flush()
                if tail:
                    yield ToolUseInputDeltaEvent(id=evt.id, partial_json=tail)
            yield dataclasses.replace(evt, input=vault.restore_deep(evt.input))
        elif isinstance(evt, (WebSearchStartEvent, WebSearchCompleteEvent)):
            changes = {"query": vault.restore(evt.query)}
            if isinstance(evt, WebSearchCompleteEvent) and evt.queries:
                changes["queries"] = vault.restore_deep(list(evt.queries))
            yield dataclasses.replace(evt, **changes)
        else:
            yield evt
    for pending in (_flush_reasoning(), _flush_text()):
        if pending:
            yield pending


def _map_strings_deep(obj, fn):
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _map_strings_deep(v, fn) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_map_strings_deep(v, fn) for v in obj]
    return obj


def _map_text_blocks(blocks: list, fn) -> list:
    """Apply ``fn`` to every model-visible string in a list of content blocks:
    'text' (text blocks), 'content' (tool_result, including one whose content
    is itself a list of blocks) and the arguments of a replayed tool call."""
    out = []
    for block in blocks:
        if isinstance(block, dict):
            nb = dict(block)
            for key in ("text", "content"):
                value = nb.get(key)
                if isinstance(value, str):
                    nb[key] = fn(value)
                elif key == "content" and isinstance(value, list):
                    nb[key] = _map_text_blocks(value, fn)
            # A replayed tool call: its arguments were restored to real values
            # when the model produced them, so they are redacted again here.
            if nb.get("type") == "tool_use" and isinstance(nb.get("input"), (dict, list)):
                nb["input"] = _map_strings_deep(nb["input"], fn)
            out.append(nb)
        else:
            out.append(block)
    return out


def _is_gemini_model_id(model_id: Optional[str]) -> bool:
    """Whether a model id denotes a Gemini model.

    Used to route Vertex models to google-genai. Vertex serves Gemini under
    ``publishers/google``, and every id there carries the family name
    (``gemini-3.6-flash``, ``gemini-flash-latest``). A third-party publisher id
    always carries a ``vendor/`` prefix instead, so the two never collide.
    """
    name = (model_id or "").strip().lower()
    return name.startswith("gemini") or "/gemini" in name


_DEFAULT_VERTEX_READ_TIMEOUT_S = 300
_DEFAULT_VERTEX_CONNECT_TIMEOUT_S = 10


def _vertex_timeout():
    """Timeout profile for Vertex's OpenAI-compatible surface.

    Third-party MaaS models on Vertex are reasoning models whose non-streaming
    latency is highly variable — measured at ~1s typical with occasional
    multi-minute outliers — so the read window is generous while connect stays
    short, keeping a genuinely unreachable endpoint fast to fail. Mirrors the
    Bedrock client's env-overridable profile.
    """
    import httpx as _httpx

    def _int_env(name: str, default: int) -> int:
        try:
            value = int(os.environ.get(name, "") or default)
        except ValueError:
            return default
        return value if value > 0 else default

    return _httpx.Timeout(
        _int_env("VERTEX_READ_TIMEOUT_S", _DEFAULT_VERTEX_READ_TIMEOUT_S),
        connect=_int_env("VERTEX_CONNECT_TIMEOUT_S", _DEFAULT_VERTEX_CONNECT_TIMEOUT_S),
    )


# Every route an Azure resource serves hangs off the same root, so any of them
# in the endpoint field is a path the admin copied rather than one we should
# honor. The portal is what puts them there: the deployment page shows a Target
# URI per surface, and the Foundry overview shows the project endpoint far more
# prominently than the resource root.
#
#   /api/projects/<name>                        Foundry project endpoint
#   /models, /models/chat/completions           Azure AI Inference
#   /openai, /openai/v1[/...]                   OpenAI-compatible v1 surface
#   /openai/deployments/<name>/<verb>           Azure OpenAI Target URI
#   /openai/responses, /openai/chat/completions Target URI of a Responses-first
#                                               deployment (e.g. GPT-6)
#   /anthropic[/v1[/messages]]                  Foundry Anthropic Target URI
#
# A path prefix that matches none of these is left alone: an APIM or reverse
# proxy fronting Azure under one is legitimate, and the routes above hang off
# that prefix exactly as they would off a bare host.
_AZURE_PORTAL_PATH_TAIL = re.compile(
    r"/(?:"
    r"api/projects/[^/]+"
    r"|models(?:/.*)?"
    r"|openai(?:/v1(?:/.*)?|/deployments/.+|/responses|/chat/completions)?"
    r"|anthropic(?:/v1(?:/messages)?)?"
    r")$"
)


def _azure_resource_root(endpoint_url: str) -> str:
    """Reduce a pasted Azure endpoint to the resource root every route hangs off.

    Admins paste whatever the portal showed them, and the surface they land on
    is chosen here rather than by the path they happened to copy — so the path
    is normalized away and each caller appends the route it needs.

    Left unnormalized, the Anthropic Target URI was the damaging one: it is not
    rejected but silently doubled, since the Anthropic base is derived by
    appending ``/anthropic`` to this result.
    """
    base = (endpoint_url or "").strip().rstrip("/")
    # Query and fragment first: the Target URI carries ``?api-version=``, which
    # would otherwise defeat the ``$`` anchor and survive into the middle of
    # the derived URL.
    base = base.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return _AZURE_PORTAL_PATH_TAIL.sub("", base)


def _azure_foundry_anthropic_base_url(endpoint_url: str) -> str:
    """Derive the Foundry Anthropic base_url from a provider endpoint.

    Foundry serves Anthropic deployments at ``<resource>/anthropic/v1/messages``
    — the native Messages API, not the OpenAI-compatible surface, which answers
    them with ``404 api_not_supported``.

    Returns the ``/anthropic`` root and NOT ``/anthropic/v1``: the Anthropic SDK
    appends its own ``/v1/messages`` to whatever base_url it is given, so
    passing the versioned path produces ``/anthropic/v1/v1/messages``.
    """
    return _azure_resource_root(endpoint_url) + "/anthropic"


def _is_azure_foundry_endpoint(endpoint_url: str) -> bool:
    """Whether an Azure endpoint is a Foundry resource, by hostname.

    Only decides which OpenAI-shaped route to use — the deployment-scoped one
    the Azure SDK builds, or ``/openai/v1``. Foundry serves both, so this is not
    a correctness fork there; it matters for a classic Azure OpenAI resource,
    which may only serve the deployment route. Defaulting anything unrecognized
    to that route therefore keeps existing providers on their proven path.

    Anthropic deployments never reach this function — they are routed by model
    family, which holds on every hostname (see _is_anthropic_model_id).
    """
    base = (endpoint_url or "").strip().rstrip("/").lower()
    host = base.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return host.endswith(_AZURE_FOUNDRY_HOST_SUFFIX) or "/openai/v1" in base


# Hosts an Azure resource itself answers on, in the public cloud and the
# sovereign ones (Azure Government, Azure operated by 21Vianet). A pasted URL on
# any other host is a gateway or proxy in front of one.
_AZURE_RESOURCE_HOST_SUFFIXES = (
    ".openai.azure.com",
    _AZURE_FOUNDRY_HOST_SUFFIX,
    ".cognitiveservices.azure.com",
    ".openai.azure.us",
    ".services.ai.azure.us",
    ".cognitiveservices.azure.us",
    ".openai.azure.cn",
    ".services.ai.azure.cn",
    ".cognitiveservices.azure.cn",
)
# Azure added the Responses API to the dated (deployment-scoped) surface in
# 2025-03-01-preview; an older api-version there answers /responses with 404.
_RESPONSES_MIN_API_DATE = "2025-03-01"
_GATEWAY_RESPONSES_API_VERSION = "2025-04-01-preview"
_DATED_API_VERSION = re.compile(r"\d{4}-\d{2}-\d{2}(?:-preview)?")


@dataclasses.dataclass(frozen=True)
class AzureGateway:
    """An API gateway (e.g. Azure API Management) that republishes an Azure
    OpenAI resource's dated API under a path of its own.

    Such a gateway serves ``<base_url>/deployments/<name>/chat/completions`` and
    ``<base_url>/responses`` — ``base_url`` stands in for the resource's
    ``/openai`` — and requires ``?api-version=`` on every call.

    ``chat_api_version`` is the gateway's own version, sent as is: a gateway
    with query-string versioning answers any other with 404. None when the URL
    names none (the client's pinned default applies). ``responses_api_version``
    is that same version when it serves Responses, the default when the URL
    names none, and None when the gateway's version predates Responses — the
    Responses route is then unreachable through this gateway, which is
    reported, not papered over by sending a version the gateway never named.
    """
    base_url: str
    chat_api_version: Optional[str]
    responses_api_version: Optional[str]


def _azure_gateway(endpoint_url: str) -> Optional[AzureGateway]:
    """The gateway an Azure endpoint points at, or None for an Azure resource.

    Recognized from what an admin pastes from the gateway's docs: a non-Azure
    host and a deployment-scoped path (``/<prefix>/deployments/<name>/...``)
    whose prefix replaces ``/openai``, so the routes the SDK derives from a
    resource root — ``/openai/deployments``, ``/openai/v1`` — exist nowhere on
    it. Not a gateway, and handled as before:
    - an Azure resource host, sovereign clouds included;
    - a proxy that keeps Azure's own ``/openai/deployments/...`` below its
      prefix (the prefix ends in ``/openai``);
    - a bare prefix with no ``/deployments``, which can't be told apart from
      such a proxy.
    """
    parts = urlsplit((endpoint_url or "").strip())
    host = (parts.hostname or "").lower()
    if not host or host.endswith(_AZURE_RESOURCE_HOST_SUFFIXES):
        return None
    match = re.search(r"/deployments(?:/|$)", parts.path)
    if match is None:
        return None
    prefix = parts.path[:match.start()].rstrip("/")
    if prefix.lower().endswith("/openai"):
        return None
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    versions = [value for key, value in pairs if key == "api-version" and value]
    api_version = versions[-1] if versions else None
    query = urlencode([(key, value) for key, value in pairs if key != "api-version"])
    if api_version is None:
        responses_api_version: Optional[str] = _GATEWAY_RESPONSES_API_VERSION
    elif _DATED_API_VERSION.fullmatch(api_version) and api_version[:10] < _RESPONSES_MIN_API_DATE:
        responses_api_version = None
    else:
        responses_api_version = api_version
    return AzureGateway(
        base_url=urlunsplit((parts.scheme, parts.netloc, prefix, query, "")),
        chat_api_version=api_version,
        responses_api_version=responses_api_version,
    )


def _retry_delay(attempt: int) -> float:
    """Jittered exponential backoff: 0.5s, 1s, 2s… capped at 4s."""
    return min(0.5 * (2 ** attempt), 4.0) + random.uniform(0, 0.25)


def _provider_error_message(exc: BaseException) -> str:
    """The provider's own error text when it is embedded in an SDK error
    ("Error code: 400 - {'error': {'message': "Unknown parameter: 'reasoning'." …"),
    else the exception text."""
    text = str(exc)
    m = re.search(r"""['"]message['"]:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""", text)
    if m:
        return (m.group(1) or m.group(2) or text).strip()
    return text + _connection_cause(exc)


def _connection_cause(exc: BaseException) -> str:
    """`` (Cause: detail)`` for an SDK connection error in ``exc``'s chain, else "".

    The OpenAI and Anthropic SDKs report every transport failure — DNS, refused
    connection, TLS, an egress-policy refusal — as a bare "Connection error.",
    so an admin testing a provider cannot tell an unreachable private endpoint
    from a typo. The cause the SDK chained holds the reason. It can name an
    internal host and why egress refused it, so it is for the admin's
    connection test only, never for errors that reach chat users.
    """
    link: Optional[BaseException] = exc
    seen: set[int] = set()
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if any(c.__name__ == "APIConnectionError" for c in type(link).__mro__):
            text = str(link)
            cause = link.__cause__ or link.__context__
            while cause is not None:
                detail = str(cause).strip()
                if detail and detail not in text:
                    return f" ({type(cause).__name__}: {detail})"
                cause = cause.__cause__ or cause.__context__
            return ""
        link = link.__cause__ or link.__context__
    return ""


class LLM:
    def __init__(
        self,
        model: LLMModel,
        usage_session_maker: Optional[Callable[[], "AsyncSession"]] = None,
        usage_context: Optional[UsageLimitContext] = None,
        pii_redactor: Optional[PiiRedactor] = None,
        reasoning_effort: Optional[str] = None,
    ):
        self._default_reasoning_effort = reasoning_effort
        self.model = model
        self.model_id = model.model_id
        self.provider = model.provider.provider_type
        # PII protection (enterprise). Resolved lazily and cached per org from
        # the model's organization, so redaction is on-by-construction at every
        # LLM call site rather than threaded through ~29 constructors. An
        # explicit ``pii_redactor`` (tests / overrides) short-circuits loading.
        self._organization_id = getattr(model, "organization_id", None)
        self._pii_redactor_override = pii_redactor
        self._pii_redactor: Optional[PiiRedactor] = pii_redactor
        self._pii_loaded = pii_redactor is not None
        # (agent scope, redactor) resolved for it; None until the first load.
        # An instance reused under another scope resolves again. An explicit
        # ``pii_redactor`` is always used as is (see _pii_cached).
        self._pii_entry: Any = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = _MAIN_LOOP
        provider_row = self.model.provider
        try:
            if is_openai_compatible(self.provider) and getattr(provider_row, "api_key", "") is None:
                # A local server may need no key, and then none is stored.
                self.api_key = None
            else:
                self.api_key = provider_row.decrypt_credentials()[0]
        except Exception as exc:
            # For most providers, failing to decrypt credentials is a hard error.
            # The exceptions are auth modes that don't need an API key: Bedrock
            # under IAM/access-key auth, Azure under Entra ID auth (tokens come
            # from azure-identity, not a stored key), and Vertex under ADC
            # (tokens come from the ambient Google credential chain).
            additional_config = getattr(self.model.provider, "additional_config", None) or {}
            auth_mode = additional_config.get("auth_mode") if isinstance(additional_config, dict) else None
            if (self.provider == "bedrock" and (auth_mode or "iam") != "api_key") or (
                self.provider == "azure" and (auth_mode or "api_key") != "api_key"
            ) or (
                self.provider == "vertex" and (auth_mode or "adc") != "service_account"
            ):
                logger.warning(
                    "Failed to decrypt credentials for %s provider in '%s' auth mode; "
                    "continuing without api_key. Error: %s",
                    self.provider,
                    auth_mode,
                    exc,
                )
                self.api_key = None
            else:
                logger.error(
                    "Failed to decrypt credentials for provider '%s': %s",
                    self.provider,
                    exc,
                )
                raise
        self._usage_session_maker = usage_session_maker
        self._usage_limit_context = usage_context
        additional_config = self.model.provider.additional_config or {}
        # Admin-configured endpoints must never reach cloud metadata (SSRF).
        for url_key in ("base_url", "endpoint_url"):
            if additional_config.get(url_key):
                check_admin_url(additional_config[url_key])
        enable_web_search = bool(additional_config.get("enable_web_search", False))
        # Optional explicit sampling temperature. Model-level config (set via
        # POST /llm/models/{id}/set_temperature, stored on LLMModel.config) wins
        # over the provider-level additional_config escape hatch. When neither is
        # set, each client keeps its default posture — the OpenAI-compatible
        # client sends no temperature at all (the endpoint's own default
        # applies, and models that reject non-default temperatures — Claude
        # Sonnet 5+, gpt-5 behind LiteLLM aliases — stop 400ing).
        model_config = getattr(self.model, "config", None) or {}
        configured_temperature = _parse_temperature(model_config.get("temperature"))
        if configured_temperature is None:
            configured_temperature = _parse_temperature(additional_config.get("temperature"))
        # Custom outbound headers: static admin-configured headers ride on the
        # client; identity forwarding rules (user.email, agent.name …) resolve
        # per request against the ambient identity AgentV2 stamps (see
        # app.ai.llm.header_injection), so a value that changes mid-run — the
        # question's agent after a tool — reaches every call of every client.
        custom_headers = static_provider_headers(additional_config) or None
        identity_headers = identity_header_resolver(additional_config)
        if self.provider == "openai":
            base_url = additional_config.get("base_url")
            if base_url and not needs_responses_for_tools(self._capability_model_id()) and not additional_config.get("use_responses_api"):
                # Custom base URL on openai provider → use Chat Completions (compatible endpoint)
                self.client = OpenAi(api_key=self.api_key, base_url=base_url, temperature=configured_temperature, default_headers=custom_headers, identity_headers=identity_headers,
                                     pin_egress=True)
            else:
                # Native OpenAI, GPT-6 and GPT-5.6 (including gateways) use
                # Responses: their tool calling on Chat Completions only works
                # with reasoning effort "none" (GPT-6 fails there by default).
                self.client = OpenAIResponsesClient(
                    api_key=self.api_key,
                    base_url=base_url,
                    enable_web_search=enable_web_search,
                    temperature=configured_temperature,
                    default_headers=custom_headers, identity_headers=identity_headers,
                    # Pin only an admin-supplied gateway; api.openai.com keeps
                    # the SDK's stock client.
                    pin_egress=bool(base_url),
                )
        elif self.provider == "anthropic":
            self.client = Anthropic(api_key=self.api_key, temperature=configured_temperature, default_headers=custom_headers, identity_headers=identity_headers)
        elif self.provider == "google":
            self.client = Google(api_key=self.api_key, temperature=configured_temperature, default_headers=custom_headers, identity_headers=identity_headers)
        elif self.provider == "azure":
            endpoint_url = additional_config.get("endpoint_url")
            if not endpoint_url:
                raise ValueError("Azure provider requires endpoint_url in additional_config")
            auth_mode = additional_config.get("auth_mode", "api_key")
            azure_ad_token_provider = None
            if auth_mode in ("entra_client_secret", "entra_default"):
                azure_ad_token_provider = self._build_entra_token_provider(auth_mode, additional_config)
            if getattr(self.model, "model_kind", "chat") == "transcription":
                # Speech-to-text is Azure Speech, not a deployment: it hangs
                # off the resource root, whatever path the admin pasted.
                if _azure_gateway(endpoint_url) is not None:
                    raise ValueError(
                        "Transcription models can't be reached through an API gateway URL "
                        "(…/deployments/…): use the Azure resource endpoint."
                    )
                self.client = AzureSpeechClient(
                    _azure_resource_root(endpoint_url),
                    api_key=self.api_key,
                    token_provider=azure_ad_token_provider,
                    default_headers=custom_headers,
                )
            elif _is_anthropic_model_id(self.model_id) and _azure_gateway(endpoint_url) is not None:
                # Such a gateway republishes the OpenAI-shaped dated API; it
                # has no route for the Messages API a Claude deployment
                # speaks, and none can be derived from its path.
                raise ValueError(
                    "Claude deployments can't be reached through an API gateway URL "
                    "(…/deployments/…): use the Azure resource endpoint for Claude models."
                )
            elif _is_anthropic_model_id(self.model_id):
                # Model family first, endpoint second. An Anthropic deployment
                # answers only on /anthropic/v1 (the native Messages API), and
                # answers there on every hostname an Azure AI Foundry resource
                # carries — so no endpoint inspection can improve on this, and
                # any that tried would get it wrong for the resource's
                # openai.azure.com alias.
                if azure_ad_token_provider is not None:
                    # The Anthropic SDK has no AAD token-provider hook; the
                    # Messages surface is reached with the resource API key.
                    logger.warning(
                        "Azure provider uses Entra ID auth, but Anthropic deployments "
                        "are served over the Messages API which only supports api_key "
                        "auth; falling back to the stored API key."
                    )
                self.client = Anthropic(
                    api_key=self.api_key,
                    base_url=_azure_foundry_anthropic_base_url(endpoint_url),
                    temperature=configured_temperature,
                    default_headers=custom_headers, identity_headers=identity_headers,
                    pin_egress=True,
                )
            else:
                # Default to Chat Completions — works in every region. Admins opt
                # into the Responses API explicitly (use_responses_api), which is
                # required for native web search and only available in some Azure
                # regions. Entra auth always uses the Azure SDK client: the
                # Responses path and the plain OpenAI client have no AAD
                # token-provider hook (Foundry serves the deployment-scoped route
                # too, so that fallback stays correct there).
                use_responses_api = bool(additional_config.get("use_responses_api", False))
                # GPT-6 / GPT-5.6 deployments reject function tools with any
                # reasoning effort on Chat Completions (GPT-6 even at its
                # default), so an agent run needs Responses. Key auth only —
                # the Responses path has no Entra token hook.
                if (
                    not use_responses_api
                    and azure_ad_token_provider is None
                    and needs_responses_for_tools(self._capability_model_id())
                ):
                    use_responses_api = True
                if use_responses_api and azure_ad_token_provider is not None:
                    logger.warning(
                        "Azure provider uses Entra ID auth; ignoring use_responses_api "
                        "(Responses API is only supported with api_key auth)."
                    )
                    use_responses_api = False
                gateway = _azure_gateway(endpoint_url)
                if gateway is not None and use_responses_api:
                    # The gateway republishes the dated surface only: Responses
                    # at <prefix>/responses?api-version=, plain prompts at
                    # <prefix>/deployments/<name>/chat/completions — both built
                    # by the Azure SDK from the prefix as its base_url. Plain
                    # prompts carry the gateway's own api-version; Responses one
                    # that serves it, or a clear refusal (see AzureGateway).
                    self.client = OpenAIResponsesClient(
                        api_key=self.api_key,
                        base_url=gateway.base_url,
                        azure_api_version=gateway.chat_api_version or AZURE_DEFAULT_API_VERSION,
                        azure_responses_api_version=gateway.responses_api_version,
                        enable_web_search=enable_web_search,
                        temperature=configured_temperature,
                        default_headers=custom_headers, identity_headers=identity_headers,
                        pin_egress=True,
                    )
                elif gateway is not None:
                    self.client = AzureClient(
                        api_key=self.api_key,
                        base_url=gateway.base_url,
                        api_version=gateway.chat_api_version,
                        temperature=configured_temperature,
                        default_headers=custom_headers, identity_headers=identity_headers,
                        azure_ad_token_provider=azure_ad_token_provider,
                    )
                elif use_responses_api:
                    self.client = OpenAIResponsesClient(
                        api_key=self.api_key,
                        base_url=self._azure_v1_base_url(endpoint_url),
                        enable_web_search=enable_web_search,
                        temperature=configured_temperature,
                        default_headers=custom_headers, identity_headers=identity_headers,
                        pin_egress=True,
                    )
                elif _is_azure_foundry_endpoint(endpoint_url) and azure_ad_token_provider is None:
                    # Foundry: OpenAI-compatible Chat Completions under /openai/v1,
                    # reached with the plain OpenAI client rather than the Azure
                    # SDK's deployment-scoped one.
                    self.client = OpenAi(
                        api_key=self.api_key,
                        base_url=self._azure_v1_base_url(endpoint_url),
                        temperature=configured_temperature,
                        default_headers=custom_headers, identity_headers=identity_headers,
                        pin_egress=True,
                    )
                else:
                    self.client = AzureClient(
                        api_key=self.api_key,
                        endpoint_url=endpoint_url,
                        temperature=configured_temperature,
                        default_headers=custom_headers, identity_headers=identity_headers,
                        azure_ad_token_provider=azure_ad_token_provider,
                    )
        elif is_openai_compatible(self.provider):
            base_url = self.model.provider.additional_config.get("base_url") if self.model.provider.additional_config else None
            if not base_url:
                raise ValueError("An OpenAI-compatible provider requires base_url in additional_config")
            verify_ssl = self.model.provider.additional_config.get("verify_ssl", True) if self.model.provider.additional_config else True
            # Use empty string for api_key if not provided (some local servers don't need auth)
            api_key = self.api_key or ""
            if additional_config.get("use_responses_api"):
                self.client = OpenAIResponsesClient(
                    api_key=api_key, base_url=base_url,
                    temperature=configured_temperature, default_headers=custom_headers, identity_headers=identity_headers,
                    verify_ssl=verify_ssl, pin_egress=True,
                )
            else:
                # Claude behind the gateway caches only what the request marks;
                # an admin whose endpoint rejects cache_control turns it off.
                cache_identity = self._capability_model_id() if self.provider == LITELLM_PROVIDER_TYPE else self.model_id
                cache_markers = (_is_anthropic_model_id(cache_identity)
                                 and additional_config.get("prompt_cache_markers", True) is not False)
                self.client = OpenAi(api_key=api_key, base_url=base_url, verify_ssl=verify_ssl, temperature=configured_temperature,
                                     default_headers=custom_headers, identity_headers=identity_headers, prompt_cache_markers=cache_markers,
                                     pin_egress=True)
        elif self.provider == "tinker":
            from app.services.model_training.tinker import INFERENCE
            self.client = OpenAi(api_key=self.api_key, base_url=INFERENCE, temperature=configured_temperature)
        elif self.provider == "sagemaker":
            from app.ai.llm.clients.sagemaker_client import SageMakerClient
            self.client = SageMakerClient(self.model.provider)
        elif self.provider == "bedrock":
            additional_config = self.model.provider.additional_config or {}
            region = additional_config.get("region")
            if not region:
                raise ValueError("Bedrock provider requires region in additional_config")
            auth_mode = additional_config.get("auth_mode", "iam")
            if auth_mode == "api_key" and not self.api_key:
                raise ValueError("Bedrock provider with auth_mode 'api_key' requires provider credentials")

            bedrock_kwargs: dict = {"region": region, "auth_mode": auth_mode, "extra_headers": custom_headers, "identity_headers": identity_headers}
            if auth_mode == "api_key":
                bedrock_kwargs["api_key"] = self.api_key
            elif auth_mode == "access_keys":
                try:
                    access_key, secret_key = self.model.provider.decrypt_credentials()
                except Exception:
                    raise ValueError("Bedrock provider with auth_mode 'access_keys' requires stored AWS credentials")
                if not access_key or not secret_key:
                    raise ValueError("Bedrock provider with auth_mode 'access_keys' requires both access key and secret key")
                bedrock_kwargs["aws_access_key_id"] = access_key
                bedrock_kwargs["aws_secret_access_key"] = secret_key
                decrypt_extra = getattr(self.model.provider, "decrypt_extra_secrets", None)
                try:
                    extra_secrets = decrypt_extra() if decrypt_extra else {}
                except Exception:
                    raise ValueError("Bedrock provider's stored AWS session token could not be decrypted")
                bedrock_kwargs["aws_session_token"] = extra_secrets.get("aws_session_token")
            if auth_mode != "api_key" and additional_config.get("role_arn"):
                bedrock_kwargs["role_arn"] = additional_config["role_arn"]
                bedrock_kwargs["external_id"] = additional_config.get("external_id")
                bedrock_kwargs["role_session_name"] = additional_config.get("role_session_name")
            self.client = BedrockClient(**bedrock_kwargs)
        elif self.provider == "vertex":
            self.client = self._build_vertex_client(additional_config, configured_temperature, custom_headers, identity_headers)
        elif self.provider == "typesafe":
            # Decision-only provider: no chat client (LLM.decide talks to it).
            self.client = None
        else:
            raise ValueError(f"Provider {self.provider} not supported")

        # Explicit capability identity for opaque deployment/gateway aliases.
        # Never infer API capabilities from an arbitrary deployment name.
        # Reasoning settings the admin set on the model card travel on the
        # client so every adapter applies the same mode / raw request fields.
        model_config = getattr(self.model, "config", None) or {}
        if self.client is None:
            return  # decision-only provider: no chat client to configure
        _mode = reasoning_mode(model_config)
        if _mode == "like" and isinstance(model_config.get("reasoning_model_id"), str):
            self.client.reasoning_model_id = model_config["reasoning_model_id"]
        self.client.reasoning_mode = _mode
        self.client.reasoning_params = reasoning_params(model_config)
        # The model's own output limit, for adapters that raise max_tokens
        # at the deepest efforts (thinking shares that limit with the reply).
        self.client.max_output_tokens = getattr(self.model, "max_output_tokens", None)
        # Admin-set images-per-request limit (self-hosted vLLM and the like);
        # the OpenAI-compatible client caps each request to it.
        from app.ai.llm.image_limit import configured_image_limit
        self.client.max_images_per_request = configured_image_limit(self.model)
        if self.provider == LITELLM_PROVIDER_TYPE:
            self.client.wire = LITELLM_PROVIDER_TYPE
            self.client.litellm_meta = litellm_meta(model_config)

    def _build_vertex_client(self, additional_config: dict, configured_temperature, custom_headers, identity_headers=None):
        """Pick the transport for a Vertex model and build its client.

        Vertex fronts three different wire protocols, each already implemented
        by one of our clients, and the model id is what selects between them —
        the same routing-by-model-family the Azure provider uses. A misrouted
        id fails as a legible 404 ``model_not_found`` rather than stalling.
        """
        project_id = additional_config.get("project_id")
        if not project_id:
            raise ValueError("Vertex provider requires project_id in additional_config")
        location = vertex_auth.normalize_location(additional_config.get("location"))
        auth_mode = additional_config.get("auth_mode", "adc")

        service_account_json = self.api_key if auth_mode == "service_account" else None
        credentials, project_id = vertex_auth.resolve_credentials(
            auth_mode=auth_mode,
            service_account_json=service_account_json,
            project_id=project_id,
        )

        if _is_anthropic_model_id(self.model_id):
            # Claude on Vertex speaks the native Messages API. base_url is
            # passed explicitly because the pinned SDK derives the global and
            # multi-region endpoints incorrectly (vertex_auth documents this).
            return Anthropic(
                vertex={
                    "project_id": project_id,
                    "region": location,
                    "credentials": credentials,
                },
                base_url=vertex_auth.anthropic_base_url(location),
                temperature=configured_temperature,
                default_headers=custom_headers, identity_headers=identity_headers,
            )

        if _is_gemini_model_id(self.model_id):
            return Google(
                vertex={
                    "project": project_id,
                    "location": location,
                    "credentials": credentials,
                },
                temperature=configured_temperature,
                default_headers=custom_headers, identity_headers=identity_headers,
            )

        # Everything else is a third-party MaaS model on the OpenAI-compatible
        # surface. Those are served only from the global endpoint, so the
        # provider's location is deliberately ignored here rather than
        # forwarding a request Vertex answers with 400 FAILED_PRECONDITION.
        if location != vertex_auth.MAAS_LOCATION:
            logger.info(
                "Vertex model '%s' is a third-party publisher model; routing to the "
                "global endpoint instead of the provider's location '%s' (Vertex serves "
                "these models only there).",
                self.model_id,
                location,
            )
        return OpenAi(
            # The SDK requires a non-empty api_key even though the auth flow
            # overwrites the Authorization header on every request. This is a
            # non-secret placeholder (see vertex_auth.OPENAI_PLACEHOLDER_API_KEY).
            api_key=vertex_auth.OPENAI_PLACEHOLDER_API_KEY,
            base_url=vertex_auth.openai_base_url(project_id, vertex_auth.MAAS_LOCATION),
            temperature=configured_temperature,
            default_headers=custom_headers, identity_headers=identity_headers,
            auth=vertex_auth.GoogleBearerAuth(vertex_auth.token_provider(credentials)),
            timeout=_vertex_timeout(),
        )

    def _build_entra_token_provider(self, auth_mode: str, additional_config: dict):
        """Build an AAD bearer-token provider for Azure OpenAI Entra ID auth.

        'entra_client_secret' authenticates as a service principal from the
        stored tenant/client ids + encrypted client secret; 'entra_default'
        walks azure-identity's DefaultAzureCredential chain (managed identity,
        workload identity, env vars, Azure CLI). get_bearer_token_provider
        caches and refreshes tokens, so the provider stays valid past the
        ~1h token lifetime for long-lived clients.
        """
        from azure.identity import (
            ClientSecretCredential,
            DefaultAzureCredential,
            get_bearer_token_provider,
        )

        if auth_mode == "entra_client_secret":
            tenant_id = additional_config.get("tenant_id")
            client_id = additional_config.get("client_id")
            try:
                _, client_secret = self.model.provider.decrypt_credentials()
            except Exception:
                client_secret = None
            if not tenant_id or not client_id or not client_secret:
                raise ValueError(
                    "Azure provider with auth_mode 'entra_client_secret' requires "
                    "tenant_id, client_id, and a stored client_secret"
                )
            credential = ClientSecretCredential(
                tenant_id=tenant_id, client_id=client_id, client_secret=client_secret
            )
        else:
            credential = DefaultAzureCredential()
        return get_bearer_token_provider(credential, "https://cognitiveservices.azure.com/.default")

    def _capability_model_id(self) -> str:
        """The model whose API capabilities apply: an admin's "behaves like"
        model for opaque deployment names, else the model id itself."""
        return capability_model_id(self.model_id, getattr(self.model, "config", None))

    @staticmethod
    def _azure_v1_base_url(endpoint_url: str) -> str:
        """Derive the ``/openai/v1`` base_url from a provider endpoint.

        The AzureClient (Chat Completions) takes the resource root
        (``https://<resource>.openai.azure.com``). The v1 surface — Responses on
        Azure OpenAI, and everything on Azure AI Foundry
        (``https://<resource>.services.ai.azure.com``) — lives under
        ``/openai/v1/`` on that same host, so admins may paste either form.
        """
        return _azure_resource_root(endpoint_url) + "/openai/v1/"

    def _validate_vision_support(
        self, images: Optional[list[ImageInput]], *, native_image_count: int = 0
    ) -> None:
        """Validate that the model supports vision if images are provided."""
        if not images and not native_image_count:
            return
        supports_vision = getattr(self.model, "supports_vision", False)
        if not supports_vision:
            raise ValueError(
                f"Model '{self.model_id}' does not support images. "
                "Please select a vision-capable model or remove images from your request."
            )

    def _pii_provider_id(self) -> Optional[str]:
        """The LLM provider this instance sends prompts to; the org may exempt
        it from PII redaction. A fallback model is a separate LLM instance, so
        the provider actually called always decides."""
        provider_id = getattr(self.model, "provider_id", None)
        if not provider_id:
            provider_id = getattr(getattr(self.model, "provider", None), "id", None)
        return str(provider_id) if provider_id else None

    @staticmethod
    def _pii_agent_scope() -> Optional[tuple]:
        """The agents this call is made for, from the run's usage attribution
        (sorted ids). None when the caller didn't say: an unknown scope, which
        applies every agent policy (fail closed)."""
        try:
            ids = get_usage_attribution().get("data_source_ids")
        except Exception:  # pragma: no cover - defensive
            return None
        if ids is None:
            return None
        return tuple(sorted({str(i) for i in ids if i}))

    def _pii_cached(self, scope):
        """``(hit, redactor)`` for ``scope``. The cache is one ``(scope,
        redactor)`` entry, written only once a load has resolved, so a call
        can never pair a scope with a redactor resolved for another one (a
        concurrent load for a new scope leaves the old entry in place)."""
        override = getattr(self, "_pii_redactor_override", None)
        if override is not None:
            return True, override
        if not hasattr(self, "_pii_entry"):
            # Built without __init__ (some tests set _pii_loaded/_pii_redactor
            # by hand): keep what it was given.
            if getattr(self, "_pii_loaded", False):
                return True, getattr(self, "_pii_redactor", None)
            return False, None
        entry = self._pii_entry
        if entry is not None and entry[0] == scope:
            return True, entry[1]
        return False, None

    def _pii_store(self, scope, redactor) -> None:
        self._pii_entry = (scope, redactor)
        self._pii_redactor = redactor
        self._pii_loaded = True

    async def _aget_pii_redactor(self) -> Optional[PiiRedactor]:
        """Async resolution of this call's PII redactor: the provider's policy
        merged with the policies of the agents in scope (cached per scope)."""
        # Tolerate objects built via object.__new__(LLM) that bypass __init__
        # (some tests do this) — no pii state means no redaction.
        if not hasattr(self, "_pii_loaded"):
            return None
        scope = self._pii_agent_scope()
        hit, cached = self._pii_cached(scope)
        if hit:
            return cached
        try:
            redactor = await load_redactor_for_call(
                self._organization_id, self._usage_session_maker, self._pii_provider_id(), scope
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("PII redactor resolution failed: %s", exc)
            redactor = None
        self._pii_store(scope, redactor)
        # This call's own result, whatever another call stored meanwhile.
        return redactor

    def _get_pii_redactor_sync(self) -> Optional[PiiRedactor]:
        """Sync resolution for the ``inference`` path (always dispatched via
        ``asyncio.to_thread``). Bridges to the app's event loop — running on the
        main thread — to run the async settings load, the same mechanism usage
        recording uses. Never blocks the loop thread on itself."""
        # Tolerate objects built via object.__new__(LLM) that bypass __init__.
        if not hasattr(self, "_pii_loaded"):
            return None
        # Read here, in the caller's context: the coroutine below runs on the
        # main loop, which doesn't see this thread's context variables.
        scope = self._pii_agent_scope()
        hit, cached = self._pii_cached(scope)
        if hit:
            return cached

        # If a loop is running on THIS thread we were (unexpectedly) called on
        # the event-loop thread rather than via to_thread. Blocking on that loop
        # would deadlock, so leave the redactor unloaded and let a later threaded
        # call resolve it. The async inference paths always load via await, so
        # streaming (the tool-use path) stays covered regardless.
        try:
            asyncio.get_running_loop()
            logger.debug("PII redactor: sync inference on loop thread; deferring load")
            return None
        except RuntimeError:
            pass

        loop = self._loop if (self._loop is not None and self._loop.is_running()) else _MAIN_LOOP
        if loop is None or not loop.is_running():
            return None  # no loop reachable yet; retry on a later call
        try:
            fut = asyncio.run_coroutine_threadsafe(
                load_redactor_for_call(
                    self._organization_id, self._usage_session_maker, self._pii_provider_id(), scope
                ),
                loop,
            )
            redactor = fut.result(timeout=10)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("PII redactor resolution (sync) failed: %s", exc)
            redactor = None
        self._pii_store(scope, redactor)
        return redactor

    def _pii_blocked(self, err: PiiPromptBlockedError) -> PiiPromptBlockedError:
        """Name the model on a block and audit it (best effort, never raises)."""
        err.attach(model=self.model_id, policy_id=err.policy_id, policy_name=err.policy_name)
        try:
            from app.ai.llm.pii.audit import record_prompt_blocked
            from app.ai.llm.pii.redactor import PiiDetectorUnavailableError

            if isinstance(err, PiiDetectorUnavailableError):
                # Recorded as a detector outage (throttled), not as a rule hit.
                self._pii_detector_failed(
                    types.SimpleNamespace(policy_id=err.policy_id, policy_name=err.policy_name), "blocked"
                )
                return err

            coro = record_prompt_blocked(
                organization_id=getattr(self, "_organization_id", None),
                provider_id=self._pii_provider_id(),
                provider_type=getattr(self, "provider", None),
                model_id=self.model_id,
                error=err,
            )
            try:
                asyncio.get_running_loop().create_task(coro)
            except RuntimeError:
                loop = getattr(self, "_loop", None)
                loop = loop if (loop is not None and loop.is_running()) else _MAIN_LOOP
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(coro, loop)
                else:
                    coro.close()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("PII block audit scheduling failed: %s", exc)
        return err

    def _pii_vault(self, redactor: Optional[PiiRedactor]) -> Optional[PiiVault]:
        """The token vault for this call, when the policy has reversible
        (``pseudonymize``) rules."""
        if redactor is None or not redactor.active or not redactor.uses_vault:
            return None
        report_id = None
        try:
            report_id = get_usage_attribution().get("report_id")
        except Exception:
            pass
        return vault_for(getattr(self, "_organization_id", None), report_id)

    def _pii_detector_failed(self, redactor: PiiRedactor, outcome: str) -> None:
        """Audit a detector outage (throttled; best effort)."""
        try:
            from app.ai.llm.pii.audit import record_detector_failed

            coro = record_detector_failed(
                organization_id=getattr(self, "_organization_id", None),
                provider_id=self._pii_provider_id(),
                model_id=self.model_id,
                policy_id=redactor.policy_id,
                policy_name=redactor.policy_name,
                outcome=outcome,
            )
            if coro is None:
                return
            try:
                asyncio.get_running_loop().create_task(coro)
            except RuntimeError:
                loop = getattr(self, "_loop", None)
                loop = loop if (loop is not None and loop.is_running()) else _MAIN_LOOP
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(coro, loop)
                else:
                    coro.close()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("PII detector-failure audit scheduling failed: %s", exc)

    async def _apply_pii_async(self, prompt: str, redactor: Optional[PiiRedactor], span, vault=None) -> str:
        """``_apply_pii`` for async callers: a policy that calls a detector
        (model inference or an HTTP round trip) is scanned in a worker thread
        so the event loop keeps serving other requests."""
        if redactor is not None and redactor.active and redactor.uses_detector:
            return await asyncio.to_thread(self._apply_pii, prompt, redactor, span, vault)
        return self._apply_pii(prompt, redactor, span, vault)

    async def _apply_pii_v2_async(self, system, messages, redactor: Optional[PiiRedactor], span, vault=None):
        if redactor is not None and redactor.active and redactor.uses_detector:
            return await asyncio.to_thread(self._apply_pii_v2, system, messages, redactor, span, vault)
        return self._apply_pii_v2(system, messages, redactor, span, vault)

    @staticmethod
    def _with_token_hint(text: Optional[str], vault: Optional[PiiVault]) -> Optional[str]:
        """Tell the model how to treat placeholders, once any were produced."""
        if vault is None or not vault.has_tokens:
            return text
        return f"{text}\n\n{MODEL_HINT}" if text else MODEL_HINT

    def _apply_pii(self, prompt: str, redactor: Optional[PiiRedactor], span, vault: Optional[PiiVault] = None) -> str:
        """Apply redaction to a prompt. Raises PiiPromptBlockedError in block
        mode. Records a non-sensitive summary on the span.

        Context markers (app.ai.llm.pii.context) are always stripped, whether
        or not a policy applies: they never reach a provider."""
        if redactor is None or not redactor.active:
            return strip_markers(prompt)
        try:
            redacted, result = redactor.apply(prompt, vault)
        except PiiPromptBlockedError as err:
            raise self._pii_blocked(err)
        if result.detector_failed:
            self._pii_detector_failed(redactor, "sent_with_pattern_rules_only")
        if result.redacted:
            try:
                span.set_attribute("llm.pii_redacted", True)
                span.set_attribute("llm.pii_rules", ",".join(m["id"] for m in result.matches))
                span.set_attribute("llm.pii_match_count", sum(m["count"] for m in result.matches))
            except Exception:
                pass
            logger.info(
                "PII protection applied (mode=%s, rules=%s)",
                redactor.mode,
                ",".join(f"{m['id']}:{m['count']}" for m in result.matches),
            )
        return redacted

    def _apply_pii_v2(self, system, messages, redactor: Optional[PiiRedactor], span, vault: Optional[PiiVault] = None):
        """Redact the system prompt and every text-bearing block across the
        conversation for the native tool-use path. Returns (system, messages).
        Raises PiiPromptBlockedError in block mode if anything matched.

        Context markers are always stripped, whether or not a policy applies."""
        if redactor is None or not redactor.active:
            return strip_markers(system), self._strip_message_markers(messages)

        all_matches: list = []
        detector_failed: list = []

        def _redact_str(value: str) -> str:
            if not isinstance(value, str) or not value:
                return value
            try:
                result = redactor.scan(value, vault)
            except PiiPromptBlockedError as err:
                raise self._pii_blocked(err)
            if result.redacted:
                all_matches.extend(result.matches)
            if result.detector_failed:
                detector_failed.append(True)
            return result.text

        new_system = _redact_str(system) if isinstance(system, str) else system

        new_messages = []
        for message in messages or []:
            content = getattr(message, "content", None)
            if isinstance(content, str):
                new_content = _redact_str(content)
            elif isinstance(content, list):
                new_content = _map_text_blocks(content, _redact_str)
            else:
                new_messages.append(message)
                continue
            new_messages.append(Message(role=message.role, content=new_content))

        if detector_failed:
            self._pii_detector_failed(redactor, "sent_with_pattern_rules_only")
        if all_matches:
            # Aggregate counts per rule for the summary/telemetry.
            agg: dict = {}
            for m in all_matches:
                entry = agg.setdefault(
                    m["id"], {"id": m["id"], "name": m["name"], "count": 0, "action": m.get("action", "replace")}
                )
                entry["count"] += m["count"]
            aggregated = list(agg.values())
            blocked = [a["name"] for a in aggregated if a.get("action") == "block"]
            try:
                span.set_attribute("llm.pii_redacted", True)
                span.set_attribute("llm.pii_rules", ",".join(a["id"] for a in aggregated))
                span.set_attribute("llm.pii_match_count", sum(a["count"] for a in aggregated))
            except Exception:
                pass
            logger.info(
                "PII protection applied (rules=%s)",
                ",".join(f"{a['id']}:{a['count']}:{a['action']}" for a in aggregated),
            )
            # Block wins: if any block-action rule matched anywhere, refuse.
            if blocked:
                raise self._pii_blocked(PiiPromptBlockedError(
                    blocked, policy_id=redactor.policy_id, policy_name=redactor.policy_name
                ))

        return new_system, new_messages

    @staticmethod
    def _strip_message_markers(messages):
        """Messages with context markers removed from every text-bearing block
        (no redaction policy applies to this call)."""
        out = []
        for message in messages or []:
            content = getattr(message, "content", None)
            if isinstance(content, str):
                out.append(Message(role=message.role, content=strip_markers(content)))
            elif isinstance(content, list):
                out.append(Message(role=message.role, content=_map_text_blocks(content, strip_markers)))
            else:
                out.append(message)
        return out

    def _effective_thinking(self, thinking: Optional[dict] = None) -> Optional[dict]:
        # Small-default is an execution policy, not merely a model selection.
        # Explicit off is translated by each adapter to its supported minimum.
        if getattr(self.model, "is_small_default", False) is True:
            return {"type": "disabled"}
        if thinking is not None:
            return thinking
        return _effort_to_thinking_config(
            getattr(self, "_default_reasoning_effort", None), self._capability_model_id()
        )

    def inference(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        images: Optional[list[ImageInput]] = None,
        usage_scope: Optional[str] = None,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
    ) -> str:
        sanitized, usage = self._inference_call(
            prompt, system=system, images=images, should_record=should_record,
        )
        self._schedule_usage_record(
            scope=usage_scope,
            scope_ref_id=usage_scope_ref_id,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_creation_tokens=usage.cache_creation_tokens,
            cache_write_5m_tokens=usage.cache_write_5m_tokens,
            cache_write_1h_tokens=usage.cache_write_1h_tokens,
            cache_write_12h_tokens=usage.cache_write_12h_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            should_record=should_record,
        )
        self._record_usage_limit_sync(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_creation_tokens=usage.cache_creation_tokens,
            cache_write_12h_tokens=usage.cache_write_12h_tokens,
            scope=usage_scope,
            scope_ref_id=usage_scope_ref_id,
            should_record=should_record,
        )
        return sanitized

    async def ainference(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        usage_scope: str,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
        usage_sink: Optional[list] = None,
    ) -> str:
        """`inference` for async callers. The provider call runs in a worker
        thread; the spend-cap update is awaited here, and so is the usage row
        unless ``usage_sink`` is given: then the row is appended to it (see
        ``usage_row``) for the caller to write many at once with
        ``write_usage_rows`` (a fan-out of calls from one tool call, where one
        write per request would contend for SQLite's single writer)."""
        attribution = get_usage_attribution()
        sanitized, usage = await asyncio.to_thread(
            self._inference_call, prompt, system=system, images=None, should_record=should_record,
        )
        if should_record and usage_sink is not None and (usage.prompt_tokens or usage.completion_tokens):
            usage_sink.append(self.usage_row(
                attribution, scope=usage_scope, scope_ref_id=usage_scope_ref_id, usage=usage))
        elif should_record and (usage.prompt_tokens or usage.completion_tokens) and self._usage_session_maker:
            await self._write_usage_record(
                attribution, scope=usage_scope, scope_ref_id=usage_scope_ref_id,
                prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens,
                cache_read_tokens=usage.cache_read_tokens, cache_creation_tokens=usage.cache_creation_tokens,
                cache_write_5m_tokens=usage.cache_write_5m_tokens, cache_write_1h_tokens=usage.cache_write_1h_tokens,
                cache_write_12h_tokens=usage.cache_write_12h_tokens, reasoning_tokens=usage.reasoning_tokens,
            )
        await self._record_usage_limit_async(
            prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens,
            scope=usage_scope, scope_ref_id=usage_scope_ref_id, should_record=should_record,
        )
        return sanitized

    def _inference_call(
        self,
        prompt: str,
        *,
        system: Optional[str],
        images: Optional[list[ImageInput]],
        should_record: bool,
    ) -> tuple[str, LLMUsage]:
        """The provider call behind inference/ainference: PII, the spend-cap
        pre-check, retries. Returns the answer and the tokens it used
        (estimated when the provider reports none); records nothing."""
        with tracer.start_as_current_span("llm.inference") as span:
            span.set_attribute("llm.model_id", self.model_id)
            span.set_attribute("llm.provider", self.provider)
            self._ensure_chat_model()
            self._validate_vision_support(images)
            _redactor = self._get_pii_redactor_sync()
            _vault = self._pii_vault(_redactor)
            prompt = self._apply_pii(prompt, _redactor, span, _vault)
            if system:
                # The system half goes to the provider too, so it gets the same
                # redaction pass as the user half.
                system = self._apply_pii(system, _redactor, span, _vault)
            if system:
                system = self._with_token_hint(system, _vault)
            else:
                prompt = self._with_token_hint(prompt, _vault)
            logger.debug("Model: %s, prompt: %s", self.model_id, prompt)
            prompt_tokens_estimate = self._count_tokens(prompt) + self._count_tokens(system or "")
            span.set_attribute("llm.prompt_tokens_estimate", prompt_tokens_estimate)
            self._check_usage_limit_sync(prompt_tokens_estimate, should_record=should_record)
            response = None
            thinking = self._effective_thinking()
            policy_kwargs = {"thinking": thinking} if thinking is not None else {}
            for _attempt in range(_MAX_SYNC_RETRIES + 1):
                try:
                    response = self.client.inference(
                        model_id=self.model_id, prompt=prompt, images=images, system=system, **policy_kwargs,
                    )
                    break
                except Exception as e:
                    if _attempt >= _MAX_SYNC_RETRIES or not _is_transient_llm_error(
                        e, provider=self.provider, model=self.model_id
                    ):
                        span.set_status(StatusCode.ERROR, str(e))
                        span.record_exception(e)
                        raise RuntimeError(f"LLM inference failed (provider={self.provider}, model={self.model_id}): {e}") from e
                    delay = _retry_delay(_attempt)
                    logger.warning(
                        "LLM inference transient error (provider=%s, model=%s); retry %d/%d in %.1fs: %s",
                        self.provider, self.model_id, _attempt + 1, _MAX_SYNC_RETRIES, delay, e,
                    )
                    span.add_event("llm.retry", {"attempt": _attempt + 1})
                    # Sync path runs via asyncio.to_thread — blocking sleep is fine.
                    time.sleep(delay)
            logger.debug("Response: %s", response)

            text, usage = self._coerce_response(response)
            if not usage.prompt_tokens and not usage.completion_tokens and hasattr(self.client, "pop_last_usage"):
                usage = self.client.pop_last_usage()
            sanitized = self._sanitize_response_text(text)
            if _vault is not None:
                # Placeholders the model used come back as the real values.
                sanitized = _vault.restore(sanitized)
            completion_tokens = usage.completion_tokens or self._count_tokens(sanitized)
            prompt_tokens = usage.prompt_tokens or prompt_tokens_estimate

            span.set_attribute("llm.prompt_tokens", prompt_tokens)
            span.set_attribute("llm.completion_tokens", completion_tokens)
            return sanitized, dataclasses.replace(
                usage, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
            )

    async def _text_stream_with_policy(self, prompt, images, *, max_output_tokens=None):
        from contextlib import aclosing

        thinking = self._effective_thinking()
        # Bounded extraction must retain the adapters' no-retry, output-limit
        # and truncation checks. Apply the same policy on that legacy route.
        if thinking is None or max_output_tokens is not None:
            options = {"max_output_tokens": max_output_tokens} if max_output_tokens is not None else {}
            if thinking is not None:
                options["thinking"] = thinking
            async with aclosing(self.client.inference_stream(
                model_id=self.model_id, prompt=prompt, images=images, **options
            )) as stream:
                async for chunk in stream:
                    yield chunk
            return
        async with aclosing(self.client.inference_stream_v2(
            model_id=self.model_id, messages=[Message(role="user", content=prompt)],
            images=images, thinking=thinking,
        )) as stream:
            async for event in stream:
                if isinstance(event, TextDeltaEvent):
                    yield event.text

    async def inference_stream(
        self,
        prompt: str,
        *,
        images: Optional[list[ImageInput]] = None,
        usage_scope: Optional[str] = None,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
        prompt_tokens_estimate: Optional[int] = None,
        preserve_text: bool = False,
        max_output_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        from app.ai.llm.private_stream import private_provider_logs
        with tracer.start_as_current_span("llm.inference_stream") as span, private_provider_logs(usage_scope == 'artifact'):
            span.set_attribute("llm.model_id", self.model_id)
            span.set_attribute("llm.provider", self.provider)
            self._ensure_chat_model()
            self._validate_vision_support(images)
            _redactor = await self._aget_pii_redactor()
            _vault = self._pii_vault(_redactor)
            prompt = self._with_token_hint(await self._apply_pii_async(prompt, _redactor, span, _vault), _vault)
            if usage_scope == 'artifact':
                logger.debug("Artifact model stream: %s (content omitted)", self.model_id)
            else:
                logger.debug("Model: %s, prompt: %s", self.model_id, prompt)
            started_payload = False
            prefix = ""
            prompt_tokens = prompt_tokens_estimate if prompt_tokens_estimate is not None else self._estimate_tokens_fast(prompt)
            span.set_attribute("llm.prompt_tokens_estimate", prompt_tokens)
            await self._check_usage_limit_async(prompt_tokens, should_record=should_record)
            completion_tokens = 0
            streamed_chunks: list[str] = []
            stream_start = time.monotonic()
            ttft_recorded = False
            try:
                from contextlib import aclosing
                options = {"max_output_tokens": max_output_tokens} if max_output_tokens is not None else {}
                async with aclosing(_restore_text_stream(
                    self._text_stream_with_policy(prompt, images, **options), _vault
                )) as provider_stream:
                    async for chunk in provider_stream:
                        if chunk is None:
                            continue
                        if not isinstance(chunk, str):
                            try:
                                chunk = str(chunk)
                            except Exception:
                                continue

                        if preserve_text:
                            if chunk and not ttft_recorded:
                                ttft_ms = (time.monotonic() - stream_start) * 1000
                                span.set_attribute("llm.ttft_ms", ttft_ms)
                                span.add_event("ttft", {"ttft_ms": ttft_ms})
                                ttft_recorded = True
                            completion_tokens += self._estimate_tokens_fast(chunk)
                            streamed_chunks.append(chunk)
                            yield chunk
                            continue

                        if "```" in chunk:
                            chunk = chunk.replace("```", "")

                        if not started_payload:
                            prefix += chunk
                            prefix = re.sub(r"^\s*```(?:[A-Za-z]+)?\s*", "", prefix)
                            prefix = re.sub(r"^\s*(?:json|JSON|python|PYTHON)\s*\r?\n", "", prefix)
                            if re.fullmatch(r"\s*(?:json|JSON|python|PYTHON)\s*", prefix or ""):
                                continue
                            prefix = re.sub(r"^\s+", "", prefix)

                            m = re.search(r"[\{\[]", prefix)
                            if not m:
                                if re.search(r"\S", prefix):
                                    started_payload = True
                                    emission = prefix
                                    prefix = ""
                                    if not ttft_recorded:
                                        ttft_ms = (time.monotonic() - stream_start) * 1000
                                        span.set_attribute("llm.ttft_ms", ttft_ms)
                                        span.add_event("ttft", {"ttft_ms": ttft_ms})
                                        ttft_recorded = True
                                    completion_tokens += self._estimate_tokens_fast(emission)
                                    streamed_chunks.append(emission)
                                    yield emission
                                else:
                                    continue
                            else:
                                started_payload = True
                                emission = prefix[m.start():]
                                prefix = ""
                                if not ttft_recorded:
                                    ttft_ms = (time.monotonic() - stream_start) * 1000
                                    span.set_attribute("llm.ttft_ms", ttft_ms)
                                    span.add_event("ttft", {"ttft_ms": ttft_ms})
                                    ttft_recorded = True
                                completion_tokens += self._estimate_tokens_fast(emission)
                                streamed_chunks.append(emission)
                                yield emission
                        else:
                            if "```" in chunk:
                                chunk = chunk.replace("```", "")
                            completion_tokens += self._estimate_tokens_fast(chunk)
                            streamed_chunks.append(chunk)
                            yield chunk
            except Exception as e:
                if usage_scope == 'artifact':
                    # Provider errors can quote private input. Retain usage and
                    # failure classification without persisting user content.
                    span.set_status(StatusCode.ERROR, "Artifact model stream failed")
                    raise RuntimeError("Artifact model stream failed") from None
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                raise RuntimeError(f"LLM streaming failed (provider={self.provider}, model={self.model_id}): {e}") from e
            finally:
                usage = LLMUsage()
                if hasattr(self.client, "pop_last_usage"):
                    usage = self.client.pop_last_usage()
                if usage.prompt_tokens or usage.completion_tokens:
                    prompt_tokens = usage.prompt_tokens or prompt_tokens
                    completion_tokens = usage.completion_tokens or completion_tokens
                else:
                    completion_tokens = self._estimate_tokens_fast("".join(streamed_chunks)) or completion_tokens

                span.set_attribute("llm.prompt_tokens", prompt_tokens)
                span.set_attribute("llm.completion_tokens", completion_tokens)
                span.set_attribute("llm.stream_chunks", len(streamed_chunks))

                self._schedule_usage_record(
                    scope=usage_scope,
                    scope_ref_id=usage_scope_ref_id,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                    cache_creation_tokens=usage.cache_creation_tokens,
                    cache_write_5m_tokens=usage.cache_write_5m_tokens,
                    cache_write_1h_tokens=usage.cache_write_1h_tokens,
                    cache_write_12h_tokens=usage.cache_write_12h_tokens,
                    reasoning_tokens=usage.reasoning_tokens,
                    should_record=should_record,
                )
                await self._record_usage_limit_async(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                    cache_creation_tokens=usage.cache_creation_tokens,
                    cache_write_12h_tokens=usage.cache_write_12h_tokens,
                    scope=usage_scope,
                    scope_ref_id=usage_scope_ref_id,
                    should_record=should_record,
                )

    async def inference_stream_v2(
        self,
        *,
        model_id: Optional[str] = None,
        messages: list[Message],
        system: Optional[str] = None,
        tools: Optional[list[ToolSpec]] = None,
        images: Optional[list[ImageInput]] = None,
        thinking: Optional[dict] = None,
        disable_parallel_tools: bool = True,
        web_search: Optional[bool] = None,
        web_search_domains: Optional[list] = None,
        require_tool: bool = False,
        usage_scope: Optional[str] = None,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
        prompt_tokens_estimate: Optional[int] = None,
    ):
        """Streaming inference with native tool_use support.

        Forwards :class:`LLMStreamEvent`s from the underlying client and records
        token usage after the stream ends (using either provider-reported usage
        or, as fallback, the prompt_tokens_estimate plus a UsageEvent count).
        """
        self._ensure_chat_model()
        target_model_id = model_id or self.model_id
        thinking = self._effective_thinking(thinking)
        native_image_count = sum(
            1 for message in messages if isinstance(message.content, list)
            for block in message.content
            if isinstance(block, dict) and block.get("type") == "image"
        )
        with tracer.start_as_current_span("llm.inference_stream_v2") as span:
            span.set_attribute("llm.model_id", target_model_id)
            span.set_attribute("llm.provider", self.provider)
            self._validate_vision_support(images, native_image_count=native_image_count)
            _redactor = await self._aget_pii_redactor()
            _vault = self._pii_vault(_redactor)
            system, messages = await self._apply_pii_v2_async(system, messages, _redactor, span, _vault)
            system = self._with_token_hint(system, _vault)

            prompt_tokens = (
                prompt_tokens_estimate
                if prompt_tokens_estimate is not None
                else 0
            )
            if not prompt_tokens:
                prompt_parts = [system or ""]
                for message in messages or []:
                    content = getattr(message, "content", "")
                    prompt_parts.append(content if isinstance(content, str) else str(content))
                prompt_tokens = self._estimate_tokens_fast("\n".join(prompt_parts))
            await self._check_usage_limit_async(prompt_tokens, should_record=should_record)
            completion_tokens = 0
            cache_read_tokens = 0
            cache_creation_tokens = 0
            cache_write_5m_tokens = 0
            cache_write_1h_tokens = 0
            cache_write_12h_tokens = 0
            reasoning_tokens = 0
            stream_start = time.monotonic()
            ttft_recorded = False

            # `web_search` (native, provider-executed) is only honored by the
            # OpenAI Responses client. Forward it just to that client so the
            # other clients' signatures stay untouched.
            client_kwargs: dict = {}
            if web_search is not None and isinstance(self.client, OpenAIResponsesClient):
                client_kwargs["web_search"] = web_search
                if web_search_domains:
                    client_kwargs["web_search_domains"] = web_search_domains
            # A required tool call (forced build) goes only to clients that
            # take it; others get the restricted tool list without forcing.
            if require_tool:
                import inspect as _inspect
                try:
                    if "require_tool" in _inspect.signature(self.client.inference_stream_v2).parameters:
                        client_kwargs["require_tool"] = True
                    else:
                        logger.info("[llm] %s cannot require a tool call; sending the restricted tools only", type(self.client).__name__)
                except (TypeError, ValueError):
                    pass

            # Bounded retry, but only while the stream hasn't produced anything:
            # once an event reached the consumer we can't transparently restart
            # (partial content may already be on the SSE wire) — mid-stream
            # failures surface to the agent-level retry/fallback instead.
            _stream_attempt = 0
            # Per-call I/O trace (off unless BOW_LLM_TRACE_FILE is set). Built
            # here so it records the post-PII request actually sent, and
            # finalized after the stream so usage/TTFT land on the same row.
            _trace_record = (
                llm_trace.build_record(
                    provider=self.provider,
                    model_id=target_model_id,
                    client=type(self.client).__name__,
                    system=system,
                    messages=messages,
                    tools=tools,
                    usage_scope=usage_scope,
                    thinking=bool(thinking),
                    image_count=len(images or []) + native_image_count,
                )
                if llm_trace.enabled()
                else None
            )
            _trace_events: dict = {}
            _trace_stop_reason = None
            while True:
                _received_any = False
                try:
                    async for evt in _restore_event_stream(self.client.inference_stream_v2(
                        model_id=target_model_id,
                        messages=messages,
                        system=system,
                        tools=tools,
                        images=images,
                        thinking=thinking,
                        disable_parallel_tools=disable_parallel_tools,
                        **client_kwargs,
                    ), _vault):
                        _received_any = True
                        if _trace_record is not None:
                            _et = getattr(evt, "type", None)
                            _trace_events[_et] = _trace_events.get(_et, 0) + 1
                            if _et == "message_stop":
                                _trace_stop_reason = getattr(evt, "stop_reason", None)
                        if not ttft_recorded and getattr(evt, "type", None) in (
                            "text_delta",
                            "tool_use_start",
                        ):
                            ttft_ms = (time.monotonic() - stream_start) * 1000
                            span.set_attribute("llm.ttft_ms", ttft_ms)
                            span.add_event("ttft", {"ttft_ms": ttft_ms})
                            ttft_recorded = True
                            if _trace_record is not None:
                                _trace_record["ttft_ms"] = round(ttft_ms, 1)

                        if isinstance(evt, UsageEvent):
                            if evt.input_tokens:
                                prompt_tokens = evt.input_tokens
                            if evt.output_tokens:
                                completion_tokens = evt.output_tokens
                            if evt.cache_read_tokens:
                                cache_read_tokens = evt.cache_read_tokens
                                span.set_attribute("llm.cache_read_tokens", cache_read_tokens)
                            if evt.cache_creation_tokens:
                                cache_creation_tokens = evt.cache_creation_tokens
                                span.set_attribute(
                                    "llm.cache_creation_tokens", cache_creation_tokens
                                )
                                cache_write_12h_tokens = evt.cache_write_12h_tokens
                            if getattr(evt, "cache_write_5m_tokens", 0) or getattr(evt, "cache_write_1h_tokens", 0):
                                cache_write_5m_tokens = evt.cache_write_5m_tokens
                                cache_write_1h_tokens = evt.cache_write_1h_tokens
                                span.set_attribute("llm.cache_write_1h_tokens", cache_write_1h_tokens)
                            if getattr(evt, "reasoning_tokens", 0):
                                reasoning_tokens = evt.reasoning_tokens
                                span.set_attribute("llm.reasoning_tokens", reasoning_tokens)

                        yield evt
                    break
                except Exception as e:
                    if (
                        not _received_any
                        and _stream_attempt < _MAX_STREAM_RETRIES
                        and _is_transient_llm_error(e, provider=self.provider, model=target_model_id)
                    ):
                        delay = _retry_delay(_stream_attempt)
                        _stream_attempt += 1
                        logger.warning(
                            "LLM v2 stream transient error (provider=%s, model=%s); retry %d/%d in %.1fs: %s",
                            self.provider, target_model_id, _stream_attempt, _MAX_STREAM_RETRIES, delay, e,
                        )
                        span.add_event("llm.retry", {"attempt": _stream_attempt})
                        await asyncio.sleep(delay)
                        continue
                    if self.provider == "tinker" and _is_transient_llm_error(e, provider=self.provider, model=target_model_id):
                        from app.services.model_training.tinker import flag_unavailable
                        try:
                            await flag_unavailable(self.model.id, self.model.organization_id)
                        except Exception:
                            logger.warning("Could not update adapter health")
                    span.set_status(StatusCode.ERROR, str(e))
                    span.record_exception(e)
                    raise RuntimeError(
                        f"LLM v2 streaming failed (provider={self.provider}, model={target_model_id}): {e}"
                    ) from e

            # Pull final usage from client if it didn't emit a UsageEvent
            if hasattr(self.client, "pop_last_usage"):
                usage = self.client.pop_last_usage()
                if usage.prompt_tokens:
                    prompt_tokens = usage.prompt_tokens
                if usage.completion_tokens:
                    completion_tokens = usage.completion_tokens

            span.set_attribute("llm.prompt_tokens", prompt_tokens)
            span.set_attribute("llm.completion_tokens", completion_tokens)

            if _trace_record is not None:
                _trace_record.update(
                    duration_ms=round((time.monotonic() - stream_start) * 1000, 1),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cache_read_tokens=cache_read_tokens,
                    cache_creation_tokens=cache_creation_tokens,
                    uncached_input_tokens=max(
                        int(prompt_tokens or 0) - int(cache_read_tokens or 0), 0
                    ),
                    stop_reason=_trace_stop_reason,
                    events=_trace_events,
                    retries=_stream_attempt,
                )
                llm_trace.write(_trace_record)

            self._schedule_usage_record(
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                cache_write_5m_tokens=cache_write_5m_tokens,
                cache_write_1h_tokens=cache_write_1h_tokens,
                cache_write_12h_tokens=cache_write_12h_tokens,
                reasoning_tokens=reasoning_tokens,
                should_record=should_record,
            )
            await self._record_usage_limit_async(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                cache_write_12h_tokens=cache_write_12h_tokens,
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                should_record=should_record,
            )

    def _ensure_chat_model(self) -> None:
        """Decision models answer typed questions (LLM.decide); they never chat."""
        kind = getattr(self.model, "model_kind", "chat")
        if kind in ("decision", "transcription"):
            raise ValueError(
                f"Model '{self.model_id}' is a {kind} model and cannot be used for chat."
            )

    async def decide(
        self,
        input_value,
        questions: list[dict],
        *,
        usage_scope: str = "decision",
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
        usage_sink: Optional[list] = None,
        timeout_ms: Optional[int] = None,
        max_attempts: int = 1,
        deadline: Optional[float] = None,
        on_retry=None,
    ):
        """Ask a decision model typed questions (see app.ai.llm.decisions).

        Returns a :class:`DecisionResult` whose ``answers`` are in the internal
        (OpenAI Decisions) shape regardless of the provider's wire format.
        Usage is recorded on ``usage_scope`` and counted toward spend caps, but
        never stamped ``routed``: the decision's own call is routing overhead,
        not a routed call that saves money against a baseline.

        ``input_value`` is text or a JSON object (a table row); with a PII
        policy every string value of an object is redacted like text.

        Every request takes a slot of the (org, model) limiter shared by all
        callers (app.ai.llm.rate_limit). ``max_attempts`` > 1 retries
        transient failures (429 honouring Retry-After, 5xx, timeouts) with
        backoff, never past ``deadline`` (time.monotonic()). ``timeout_ms``
        overrides the model's per-request timeout for this call.
        """
        from app.ai.llm.decisions import (
            DECISION_PROVIDER_TYPES, DecisionClient, DecisionError, base_url_for, decision_settings,
        )
        if getattr(self.model, "model_kind", "chat") != "decision":
            raise DecisionError(f"Model '{self.model_id}' is not a decision model.")
        if self.provider not in DECISION_PROVIDER_TYPES:
            raise DecisionError(f"Provider '{self.provider}' has no decision API.")
        provider = self.model.provider
        base_url = base_url_for(provider)
        if not base_url:
            raise DecisionError("The provider has no base URL for decisions.")
        additional_config = provider.additional_config or {}
        headers = dict(static_provider_headers(additional_config) or {})
        api_key = self.api_key
        if self.provider == "azure":
            auth_mode = additional_config.get("auth_mode", "api_key")
            if auth_mode in ("entra_client_secret", "entra_default"):
                # Same Entra ID token chat uses (Cognitive Services scope, the
                # one Microsoft's Decision-1 sample requests). No API key exists
                # in these modes.
                try:
                    token_provider = self._build_entra_token_provider(auth_mode, additional_config)
                    token = await asyncio.to_thread(token_provider)
                except Exception as exc:
                    raise DecisionError(f"Could not get an Entra ID token: {exc.__class__.__name__}") from exc
                headers["Authorization"] = f"Bearer {token}"
            elif api_key:
                headers.setdefault("api-key", api_key)
            api_key = None
        settings = decision_settings(self.model)
        if isinstance(input_value, str):
            input_value = await self._apply_pii_async(input_value, await self._aget_pii_redactor(), None)
        elif isinstance(input_value, dict):
            redactor = await self._aget_pii_redactor()
            redacted = {}
            for k, v in input_value.items():
                redacted[k] = (await self._apply_pii_async(v, redactor, None)) if isinstance(v, str) else v
            input_value = redacted
        estimate = self._count_tokens(str(input_value)) + self._count_tokens(str(questions))
        await self._check_usage_limit_async(estimate, should_record=should_record)
        client = DecisionClient(
            base_url=base_url, api_key=api_key, settings=settings, headers=headers,
            verify_ssl=additional_config.get("verify_ssl", True) is not False,
            pin_egress=bool(additional_config.get("base_url") or additional_config.get("endpoint_url")),
        )
        from app.ai.llm.rate_limit import call_with_retries, limiter_for_model
        limiter = limiter_for_model(self.model)
        with tracer.start_as_current_span("llm.decide") as span:
            span.set_attribute("llm.model_id", self.model_id)
            span.set_attribute("llm.provider", self.provider)
            result = await call_with_retries(
                limiter, lambda: client.decide(input_value, questions, timeout_ms=timeout_ms),
                max_attempts=max(1, int(max_attempts)), deadline=deadline,
                is_transient=lambda e: isinstance(e, DecisionError) and e.transient,
                retry_after_of=lambda e: getattr(e, "retry_after", None),
                is_rate_limited=lambda e: getattr(e, "status_code", None) == 429,
                on_retry=on_retry,
            )
            span.set_attribute("llm.prompt_tokens", result.input_tokens)
            span.set_attribute("llm.latency_ms", result.latency_ms)
        if usage_sink is not None:
            if should_record and (result.input_tokens or result.output_tokens):
                usage_sink.append(self.usage_row(
                    get_usage_attribution(), scope=usage_scope, scope_ref_id=usage_scope_ref_id,
                    usage=LLMUsage(prompt_tokens=result.input_tokens, completion_tokens=result.output_tokens),
                    routed=False))
        else:
            await self._record_usage_now(
                scope=usage_scope, scope_ref_id=usage_scope_ref_id,
                prompt_tokens=result.input_tokens, completion_tokens=result.output_tokens,
                should_record=should_record,
            )
        await self._record_usage_limit_async(
            prompt_tokens=result.input_tokens, completion_tokens=result.output_tokens,
            scope=usage_scope, scope_ref_id=usage_scope_ref_id, should_record=should_record,
        )
        return result

    async def _record_usage_now(
        self, *, scope: str, scope_ref_id: Optional[str], prompt_tokens: int,
        completion_tokens: int, should_record: bool,
    ) -> None:
        """Awaited (not background) usage record, never marked routed. Used by
        decide(): one call per run, and its row must exist when the run's cost
        is rolled up."""
        if not should_record or ((prompt_tokens or 0) == 0 and (completion_tokens or 0) == 0):
            return
        session_maker = self._usage_session_maker
        if session_maker is None:
            return
        attribution = get_usage_attribution()
        try:
            async with session_maker() as session:
                await LLMUsageRecorderService(session).record(
                    scope=scope, scope_ref_id=scope_ref_id, llm_model=self.model,
                    prompt_tokens=prompt_tokens or 0, completion_tokens=completion_tokens or 0,
                    organization_id=attribution.get("organization_id") or getattr(self.model, "organization_id", None),
                    user_id=attribution.get("user_id"),
                    report_id=attribution.get("report_id"),
                    agent_execution_id=attribution.get("agent_execution_id"),
                    data_source_id=attribution.get("data_source_id"),
                    routed=False,
                    baseline_model_id=None,
                )
                await session.commit()
        except Exception as exc:
            logger.warning("Skipping decision usage record after failure: %s", exc)

    def _validate_image_generation_support(self) -> None:
        """Raise if the selected model is not an image-generation model."""
        if not getattr(self.model, "supports_image_generation", False):
            raise ValueError(
                f"Model '{self.model_id}' does not support image generation. "
                "Select an image-generation model (e.g. gpt-image-2.5-sunburst)."
            )

    async def generate_image(
        self,
        prompt: str,
        *,
        size: Optional[str] = None,
        quality: Optional[str] = None,
        images: Optional[list[ImageInput]] = None,
        usage_scope: Optional[str] = None,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
    ) -> ImageOutput:
        """Generate an image and return it as an :class:`ImageOutput`.

        Gated by the model's ``supports_image_generation`` capability. Token usage
        (image models report image-token counts) is recorded through the same
        pipeline as text calls so cost/monitoring stay populated.
        """
        with tracer.start_as_current_span("llm.generate_image") as span:
            span.set_attribute("llm.model_id", self.model_id)
            span.set_attribute("llm.provider", self.provider)
            self._validate_image_generation_support()
            # The image prompt leaves for the provider like any other prompt.
            prompt = await self._apply_pii_async(prompt, await self._aget_pii_redactor(), span)
            try:
                result = await self.client.generate_image(
                    model_id=self.model_id,
                    prompt=prompt,
                    size=size,
                    quality=quality,
                    images=images,
                )
            except Exception as e:
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                raise RuntimeError(
                    f"Image generation failed (provider={self.provider}, model={self.model_id}): {e}"
                ) from e

            usage = result.usage or LLMUsage()
            prompt_tokens = usage.prompt_tokens
            completion_tokens = usage.completion_tokens
            span.set_attribute("llm.prompt_tokens", prompt_tokens)
            span.set_attribute("llm.completion_tokens", completion_tokens)

            self._schedule_usage_record(
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                should_record=should_record,
            )
            await self._record_usage_limit_async(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                should_record=should_record,
            )
            return result

    async def transcribe(
        self,
        audio: bytes,
        *,
        filename: str,
        usage_scope: Optional[str] = None,
        usage_scope_ref_id: Optional[str] = None,
        should_record: bool = True,
    ) -> Transcription:
        """Turn recorded speech into text with a transcription model.

        The audio goes to the provider as recorded: PII rules read text, so
        they apply to the transcript once it is used as a prompt, not here.
        Transcription is billed per second of audio, and the seconds are
        recorded as the call's prompt tokens (see the catalog entry's rate).
        """
        with tracer.start_as_current_span("llm.transcribe") as span:
            span.set_attribute("llm.model_id", self.model_id)
            span.set_attribute("llm.provider", self.provider)
            if getattr(self.model, "model_kind", "chat") != "transcription":
                raise ValueError(f"Model '{self.model_id}' is not a transcription model.")
            try:
                result = await self.client.transcribe(model_id=self.model_id, audio=audio, filename=filename)
            except Exception as e:
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                raise RuntimeError(
                    f"Transcription failed (provider={self.provider}, model={self.model_id}): {e}"
                ) from e

            seconds = max(int(math.ceil(result.seconds or 0)), 0)
            span.set_attribute("llm.audio_seconds", seconds)
            self._schedule_usage_record(
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                prompt_tokens=seconds,
                completion_tokens=0,
                should_record=should_record,
            )
            await self._record_usage_limit_async(
                prompt_tokens=seconds,
                completion_tokens=0,
                scope=usage_scope,
                scope_ref_id=usage_scope_ref_id,
                should_record=should_record,
            )
            return result

    async def test_connection(self, prompt: str = "Hello, how are you?"):
        logger.info("Testing LLM connection: provider=%s, model=%s", self.provider, self.model_id)
        try:
            test_stream = ""
            async for chunk in self.inference_stream(prompt, should_record=False):
                if not chunk:
                    continue
                test_stream += chunk
                if len(test_stream) > 100:
                    break

            if not test_stream:
                logger.warning("LLM test connection returned empty response: provider=%s, model=%s", self.provider, self.model_id)
                return {
                    "success": False,
                    "message": "No response from the model, streaming request failed",
                }

        except Exception as e:
            logger.error("LLM test connection failed: provider=%s, model=%s, error=%s", self.provider, self.model_id, e, exc_info=True)
            return {
                "success": False,
                # The admin testing the provider gets the network cause too.
                "message": str(e) + _connection_cause(e) + self._bedrock_access_hint(e),
            }

        logger.info("LLM test connection successful: provider=%s, model=%s", self.provider, self.model_id)
        return {
            "success": True,
            "message": "Successfully connected to LLM",
        }

    def _bedrock_access_hint(self, exc: BaseException) -> str:
        """For a Bedrock AccessDenied signed as an IAM user with no role set:
        the most common cause is a setup where that user may only assume a
        role that has the Bedrock permissions."""
        if self.provider != "bedrock":
            return ""
        cfg = getattr(self.model.provider, "additional_config", None) or {}
        if cfg.get("role_arn") or (cfg.get("auth_mode") or "iam") == "api_key":
            return ""
        text = str(exc)
        if "AccessDenied" not in text or ":user/" not in text:
            return ""
        return (
            " Hint: requests are signed as this IAM user directly. If your setup "
            "requires assuming a role for Bedrock, set Role ARN in the provider settings."
        )

    _API_NAMES = {
        "OpenAi": "Chat Completions",
        "AzureClient": "Chat Completions",
        "OpenAIResponsesClient": "Responses",
        "Anthropic": "Messages",
        "BedrockClient": "Converse",
        "Google": "generateContent",
    }

    def api_name(self) -> str:
        """The provider API this model's requests go through — raw reasoning
        fields must use that API's parameter names."""
        return self._API_NAMES.get(type(self.client).__name__, type(self.client).__name__)

    async def test_agent_call(self, effort: Optional[str] = None) -> dict:
        """One tiny request shaped like an agent turn: a function tool plus,
        optionally, a reasoning effort. The plain connection test streams text
        with no tools, which passes for endpoints that then fail every agent
        run (e.g. GPT-6 on Chat Completions rejects tools at its default
        effort). Reports what the effort ran as and whether reasoning came back.
        """
        from app.ai.llm.reasoning import (
            _effort_to_thinking_config, clamp_effort, efforts_for_client, client_mode,
        )
        from app.ai.llm.types import Message, ToolSpec, ReasoningDeltaEvent, UsageEvent, TextDeltaEvent, ToolUseCompleteEvent

        efforts = efforts_for_client(self.client, self.model_id)
        runs_as = clamp_effort(effort, efforts) if effort else None
        thinking = _effort_to_thinking_config(effort, self._capability_model_id()) if effort else None
        tool = ToolSpec(
            name="get_row_count",
            description="Return the number of rows in a table.",
            input_schema={"type": "object", "properties": {"table": {"type": "string"}}},
        )
        started = time.monotonic()
        reasoning_chars = 0
        reasoning_tokens = 0
        got_output = False
        try:
            async for event in self.inference_stream_v2(
                messages=[Message(role="user", content="Reply with the single word: ok")],
                tools=[tool],
                thinking=thinking,
                should_record=False,
            ):
                if isinstance(event, ReasoningDeltaEvent):
                    reasoning_chars += len(event.text or "")
                elif isinstance(event, UsageEvent):
                    reasoning_tokens = max(reasoning_tokens, int(event.reasoning_tokens or 0))
                elif isinstance(event, (TextDeltaEvent, ToolUseCompleteEvent)):
                    got_output = True
        except Exception as e:
            logger.warning("LLM agent-call test failed: provider=%s, model=%s, effort=%s, error=%s",
                           self.provider, self.model_id, effort, e)
            return {
                "success": False,
                "message": _provider_error_message(e),
                "effort": effort,
                "runs_as": runs_as,
                "mode": client_mode(self.client),
                "api": self.api_name(),
            }
        return {
            "success": got_output,
            "message": "OK" if got_output else "The model returned no output",
            "effort": effort,
            "runs_as": runs_as,
            "mode": client_mode(self.client),
            "api": self.api_name(),
            "reasoning_tokens": reasoning_tokens,
            "reasoning_chars": reasoning_chars,
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    def _coerce_response(self, response) -> tuple[str, LLMUsage]:
        if isinstance(response, LLMResponse):
            return response.text, response.usage or LLMUsage()
        if isinstance(response, tuple) and response:
            text = response[0]
            usage_raw = response[1] if len(response) > 1 else None
            usage = self._coerce_usage(usage_raw)
            return text, usage
        usage = self._coerce_usage(getattr(response, "usage", None))
        return response, usage

    @staticmethod
    def _coerce_usage(raw) -> LLMUsage:
        if isinstance(raw, LLMUsage):
            return raw
        if isinstance(raw, dict):
            return LLMUsage(
                prompt_tokens=int(raw.get("prompt_tokens", 0) or 0),
                completion_tokens=int(raw.get("completion_tokens", 0) or 0),
            )
        return LLMUsage()

    def _sanitize_response_text(self, response: str) -> str:
        try:
            if not isinstance(response, str):
                response = str(response)
            response = re.sub(r"^\s*```(?:[A-Za-z0-9_\-]+)?\s*\r?\n", "", response)
            response = re.sub(r"^\s*(?:json|python)\s*\r?\n", "", response, flags=re.IGNORECASE)
            response = re.sub(r"(?m)^\s*```\s*$", "", response)
            return response
        except Exception:
            raise RuntimeError("LLM inference returned a non-string response that could not be sanitized")

    def _count_tokens(self, text: str) -> int:
        if not text:
            return 0
        try:
            return count_tokens(text, getattr(self.model, "model_id", None))
        except Exception:
            return 0

    def _estimate_tokens_fast(self, text: str) -> int:
        try:
            return estimate_tokens_fast(text)
        except Exception:
            return 0

    def _quota_total_tokens(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ) -> int:
        total = (prompt_tokens or 0) + (completion_tokens or 0)
        if self.provider == "anthropic":
            total += (cache_read_tokens or 0) + (cache_creation_tokens or 0)
        return max(int(total), 0)

    def _quota_cost_micro_usd(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
    ) -> int:
        """Dollar cost of this call, in micro-USD, for the spend quota.

        Reuses the same per-model rate math as the LLM usage recorder so the
        spend counter and the Cost console stay consistent. Returns 0 when the
        model has no configured rates.
        """
        try:
            input_cost = LLMUsageRecorderService._calc_input_cost(
                self.model,
                prompt_tokens or 0,
                cache_read_tokens or 0,
                cache_creation_tokens or 0,
                self.provider,
                cache_write_12h_tokens=cache_write_12h_tokens,
            )
            output_cost = LLMUsageRecorderService._calc_output_cost(
                self.model, completion_tokens or 0, prompt_tokens or 0,
                cache_read_tokens=cache_read_tokens or 0,
                cache_write_tokens=cache_creation_tokens or 0,
            )
        except Exception:
            return 0
        return max(int(round((input_cost + output_cost) * 1_000_000)), 0)

    def _check_usage_limit_sync(self, requested_tokens: int, *, should_record: bool) -> None:
        """Pre-LLM-call quota check. Routed through the context cache so
        steady-state checks are in-memory (no DB roundtrip per call).
        """
        context = self._usage_limit_context
        if not should_record or context is None or context.session_maker is None:
            return
        context.run_blocking(context.check_tokens(requested_tokens))

    async def preconnect(self) -> bool:
        """Open a connection to the provider ahead of the first call, so the
        call does not pay for TCP + TLS (app.core.llm_transport.preconnect).
        Best effort; False when the client has no shared pool."""
        try:
            from app.core.llm_transport import preconnect
            sdk = getattr(getattr(self, "client", None), "async_client", None)
            http = getattr(sdk, "_client", None)
            base = str(getattr(sdk, "base_url", "") or "")
            return await preconnect(http, base)
        except Exception:
            return False

    async def _check_usage_limit_async(self, requested_tokens: int, *, should_record: bool) -> None:
        """Async variant of the cache-aware quota check."""
        context = self._usage_limit_context
        if not should_record or context is None or context.session_maker is None:
            return
        await context.check_tokens(requested_tokens)

    def _record_usage_limit_sync(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
        scope: Optional[str],
        scope_ref_id: Optional[str],
        should_record: bool,
    ) -> None:
        """Record tokens against the per-agent quota accumulator.

        Used to issue a synchronous DB write (FOR UPDATE + UPDATE) that
        blocked every LLM call on a row lock. Now it just bumps an
        in-memory counter on the shared `UsageLimitContext`; the agent
        flushes once at end of run via `context.flush()`.
        """
        context = self._usage_limit_context
        if not should_record or context is None or context.session_maker is None:
            return
        total_tokens = self._quota_total_tokens(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
        )
        if total_tokens <= 0:
            return
        metadata = {
            "provider": self.provider,
            "model_id": self.model_id,
            "scope": scope or context.source,
            "scope_ref_id": scope_ref_id or context.source_ref_id,
            "prompt_tokens": prompt_tokens or 0,
            "completion_tokens": completion_tokens or 0,
            "cache_read_tokens": cache_read_tokens or 0,
            "cache_creation_tokens": cache_creation_tokens or 0,
        }
        context.add_tokens(total_tokens, metadata)
        cost_micro = self._quota_cost_micro_usd(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_write_12h_tokens=cache_write_12h_tokens,
        )
        if cost_micro > 0:
            context.add_cost(cost_micro, metadata)

    async def _record_usage_limit_async(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
        scope: Optional[str],
        scope_ref_id: Optional[str],
        should_record: bool,
    ) -> None:
        """Async variant — same in-memory accumulation, never blocks on DB."""
        # Same accounting as the sync path; nothing in it awaits.
        self._record_usage_limit_sync(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_write_12h_tokens=cache_write_12h_tokens,
            scope=scope,
            scope_ref_id=scope_ref_id,
            should_record=should_record,
        )

    def _schedule_usage_record(
        self,
        *,
        scope: Optional[str],
        scope_ref_id: Optional[str],
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_write_5m_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
        reasoning_tokens: int = 0,
        should_record: bool,
    ):
        if not should_record or ((prompt_tokens or 0) == 0 and (completion_tokens or 0) == 0):
            return
        # Safety net: a call that reaches here with tokens but no scope is a
        # call site that forgot to label itself. Rather than silently dropping
        # the record (the old behavior, which made tokens vanish from
        # /monitoring), record it under "unscoped" and warn so it's visible.
        if not scope:
            logger.warning(
                "LLM usage recorded without a usage_scope (provider=%s model=%s); "
                "labeling as 'unscoped'. Add usage_scope at the call site.",
                self.provider, self.model_id,
            )
            scope = "unscoped"
        session_maker = self._usage_session_maker
        if session_maker is None:
            return

        # Snapshot attribution NOW, synchronously, while we're still in the LLM
        # call's own context. The actual DB write runs on a background task /
        # worker thread where the contextvar may not have propagated.
        attribution = get_usage_attribution()

        async def _record_usage():
            await self._write_usage_record(
                attribution, scope=scope, scope_ref_id=scope_ref_id,
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                cache_read_tokens=cache_read_tokens, cache_creation_tokens=cache_creation_tokens,
                cache_write_5m_tokens=cache_write_5m_tokens, cache_write_1h_tokens=cache_write_1h_tokens,
                cache_write_12h_tokens=cache_write_12h_tokens, reasoning_tokens=reasoning_tokens,
            )

        global _MAIN_LOOP
        try:
            loop = asyncio.get_running_loop()
            _MAIN_LOOP = loop
        except RuntimeError:
            # Called from a worker thread (e.g. asyncio.to_thread(llm.inference)).
            # Fall back to the main loop captured from a previous async call.
            loop = _MAIN_LOOP if (_MAIN_LOOP is not None and _MAIN_LOOP.is_running()) else None
            if loop is None:
                logger.debug("Skipping LLM usage recording; no running loop for scope %s", scope)
                return
            try:
                asyncio.run_coroutine_threadsafe(_record_usage(), loop)
            except Exception as exc:
                logger.warning("Unable to schedule LLM usage recording (threadsafe): %s", exc)
            return
        try:
            task = loop.create_task(_record_usage())
            # Retain a strong reference until the task finishes so it can't be
            # GC'd mid-flight (see _PENDING_RECORD_TASKS note above).
            _PENDING_RECORD_TASKS.add(task)
            task.add_done_callback(_PENDING_RECORD_TASKS.discard)
        except Exception as exc:
            logger.warning("Unable to schedule LLM usage recording: %s", exc)

    async def _write_usage_record(
        self,
        attribution: dict,
        *,
        scope: str,
        scope_ref_id: Optional[str],
        prompt_tokens: int,
        completion_tokens: int,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_write_5m_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
        reasoning_tokens: int = 0,
    ) -> None:
        """Write one usage row, retrying SQLite lock contention. Never raises."""
        session_maker = self._usage_session_maker
        if session_maker is None:
            return
        # SQLite: the agent's writer transaction can hold the lock while a
        # tool/code execution is in flight, so the first attempt may lose.
        # This is a background task — a few spaced retries recover nearly
        # every record instead of silently dropping it (these rows back
        # /monitoring and cost accounting; the drop was measurable — see
        # docs/feedback-loops/agent-latency-deep-dive.md).
        delays = (0.0, 0.5, 2.0, 5.0)
        for attempt, delay in enumerate(delays, start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                async with session_maker() as session:
                    recorder = LLMUsageRecorderService(session)
                    await recorder.record(
                        scope=scope,
                        scope_ref_id=scope_ref_id,
                        llm_model=self.model,
                        prompt_tokens=prompt_tokens or 0,
                        completion_tokens=completion_tokens or 0,
                        cache_read_tokens=cache_read_tokens or 0,
                        cache_creation_tokens=cache_creation_tokens or 0,
                        cache_write_5m_tokens=cache_write_5m_tokens or 0,
                        cache_write_1h_tokens=cache_write_1h_tokens or 0,
                        cache_write_12h_tokens=cache_write_12h_tokens or 0,
                        reasoning_tokens=reasoning_tokens or 0,
                        organization_id=attribution.get("organization_id"),
                        user_id=attribution.get("user_id"),
                        report_id=attribution.get("report_id"),
                        agent_execution_id=attribution.get("agent_execution_id"),
                        data_source_id=attribution.get("data_source_id"),
                        routed=bool(attribution.get("routed")),
                        baseline_model_id=attribution.get("baseline_model_id"),
                    )
                    await session.commit()
                    # A record landing after the run finished (late judge
                    # scoring) re-rolls the run's cost/tokens; in-flight
                    # runs are rolled up at their own finish.
                    _ae_id = attribution.get("agent_execution_id")
                    if _ae_id:
                        from app.services.diagnosis.rollup import refresh_if_finished
                        await refresh_if_finished(session, _ae_id)
                return
            except Exception as exc:
                if self._is_sqlite_lock_error(exc):
                    if attempt < len(delays):
                        continue
                    logger.warning(
                        "Dropping LLM usage record after %d lock retries: scope=%s",
                        attempt, scope,
                    )
                    return
                logger.warning("Skipping LLM usage record after unexpected failure: %s", exc)
                return

    def usage_row(self, attribution: dict, *, scope: str, scope_ref_id: Optional[str],
                  usage: LLMUsage, routed: Optional[bool] = None) -> dict:
        """One usage record, not yet written (see ``write_usage_rows``)."""
        return {
            "llm_model": self.model, "scope": scope, "scope_ref_id": scope_ref_id,
            "prompt_tokens": usage.prompt_tokens or 0, "completion_tokens": usage.completion_tokens or 0,
            "cache_read_tokens": usage.cache_read_tokens or 0,
            "cache_creation_tokens": usage.cache_creation_tokens or 0,
            "cache_write_5m_tokens": usage.cache_write_5m_tokens or 0,
            "cache_write_1h_tokens": usage.cache_write_1h_tokens or 0,
            "cache_write_12h_tokens": usage.cache_write_12h_tokens or 0,
            "reasoning_tokens": usage.reasoning_tokens or 0,
            "organization_id": attribution.get("organization_id") or getattr(self.model, "organization_id", None),
            "user_id": attribution.get("user_id"),
            "report_id": attribution.get("report_id"),
            "agent_execution_id": attribution.get("agent_execution_id"),
            "data_source_id": attribution.get("data_source_id"),
            "routed": bool(attribution.get("routed")) if routed is None else routed,
            "baseline_model_id": attribution.get("baseline_model_id") if routed is not False else None,
        }

    @staticmethod
    async def write_usage_rows(session_maker, rows: list, *,
                               delays=(0.0, 0.5, 2.0, 5.0, 15.0, 30.0)) -> bool:
        """Write ``usage_row`` dicts in one transaction, retrying SQLite lock
        contention. Returns whether they were written. Never raises."""
        if not rows or session_maker is None:
            return True
        for attempt, delay in enumerate(delays, start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                async with session_maker() as session:
                    recorder = LLMUsageRecorderService(session)
                    for row in rows:
                        await recorder.record(**row)
                    await session.commit()
                    from app.services.diagnosis.rollup import refresh_if_finished
                    for ae_id in {r.get("agent_execution_id") for r in rows if r.get("agent_execution_id")}:
                        await refresh_if_finished(session, ae_id)
                return True
            except Exception as exc:
                if LLM._is_sqlite_lock_error(exc) and attempt < len(delays):
                    continue
                logger.warning("Dropping %d LLM usage records (scope=%s) after %d attempts: %s",
                               len(rows), rows[0].get("scope"), attempt, exc)
                return False
        return False

    @staticmethod
    def _is_sqlite_lock_error(exc: Exception) -> bool:
        if not isinstance(exc, OperationalError):
            return False
        message = str(exc).lower()
        return "database is locked" in message or "database table is locked" in message
