import asyncio
import json

from app.ai.llm.clients.chat_effort import apply_chat_reasoning, create_chat_stream
from app.ai.llm.reasoning import capability_model
from app.ai.llm.sampling import apply_sampling_defaults, rejected_extension, without_extension
from app.ai.llm.think_tags import StreamTextRouter, think_hold_chars
from app.ai.llm.tool_schema import flatten_tool_schema
from app.ai.llm.toolcall_args import parse_tool_call_arguments
import os
import time
import uuid
from typing import AsyncGenerator, AsyncIterator, Any, Optional

from urllib.parse import parse_qsl, urlsplit, urlunsplit

import logging

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient, DefaultHttpxClient, OpenAI

from app.ai.llm.header_injection import IdentityHeaders, httpx_identity_hooks
from app.ai.llm.image_limit import (
    cap_openai_images,
    count_openai_images,
    image_limit_from_error,
    learned_image_limit,
    min_limit,
    remember_image_limit,
)

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.types import (
    ImageInput,
    ImageOutput,
    Transcription,
    LLMResponse,
    LLMStreamEvent,
    LLMUsage,
    Message,
    MessageStopEvent,
    ToolSpec,
    ToolUseCompleteEvent,
    ToolUseInputDeltaEvent,
    ToolUseStartEvent,
    UsageEvent,
)


logger = logging.getLogger(__name__)

# The clock for stream timing; a name of its own so tests can step it.
_now = time.monotonic


def split_base_url_query(base_url: str) -> tuple[str, Optional[dict[str, str]]]:
    """Split a query string off an admin-entered base_url, for ``default_query``.

    The SDK joins the route onto base_url as plain text, so a base_url that
    carries a query (an Azure API Management gateway in front of Azure OpenAI
    needs ``?api-version=``) came out as ``...?api-version=X/chat/completions``
    and the gateway answered 404. Sending the parameters as the SDK's
    ``default_query`` puts them on every request, after the route.
    """
    parts = urlsplit(base_url)
    if not parts.query:
        return base_url, None
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = dict(pairs)
    if len(query) < len(pairs):
        # The SDK serializes a list-valued parameter as key[]=a&key[]=b, so a
        # repeated key can't be sent back as it was written; dropping all but
        # one value would change the request silently.
        repeated = sorted({key for key, _ in pairs if sum(k == key for k, _ in pairs) > 1})
        raise ValueError(
            f"The base URL repeats the query parameter {', '.join(repeated)}; "
            "each parameter can appear only once."
        )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")), query or None


def pinned_openai_http_clients(http_kwargs: dict[str, Any], sync_hooks=None, async_hooks=None):
    """(sync, async) httpx clients for the OpenAI SDK whose connections are
    pinned (admin tier). Keeps the timeouts each path had before: the SDK's
    own defaults when nothing was overridden, plain httpx otherwise."""
    import openai
    from app.core.egress import AsyncPinnedTransport, PinnedTransport, Policy

    from app.core.tls import shared_ssl_context

    kw = dict(http_kwargs)
    if http_kwargs:
        sync_cls, async_cls = httpx.Client, httpx.AsyncClient
    else:
        sync_cls, async_cls = openai.DefaultHttpxClient, openai.DefaultAsyncHttpxClient
    # verify=False stays off; otherwise the process-wide context (app.core.tls).
    verify = kw.pop("verify") if "verify" in kw else shared_ssl_context()
    if verify is shared_ssl_context():
        # Shared, process-wide pinned pool (app.core.llm_transport).
        from app.core.llm_transport import shared_transports
        sync_t, async_t = shared_transports(pinned=True)
    else:
        sync_t = PinnedTransport(Policy.ADMIN, verify=verify)
        async_t = AsyncPinnedTransport(Policy.ADMIN, verify=verify)
    return (
        sync_cls(transport=sync_t, verify=verify, **kw,
                 **({"event_hooks": sync_hooks} if sync_hooks else {})),
        async_cls(transport=async_t, verify=verify, **kw,
                  **({"event_hooks": async_hooks} if async_hooks else {})),
    )


def _starts_new_call(current: dict, tc_delta: Any) -> bool:
    """Whether a tool-call delta under an index already in use begins another call.

    A different real id always does. A call whose id was minted (the server
    sent none) cannot be told apart by id, so a new id or a name starts another
    call once the open call's arguments already form a complete JSON object:
    a later delta of the same call brings only argument text.
    """
    if current["minted"]:
        if not (tc_delta.id or getattr(tc_delta.function, "name", None)):
            return False
        try:
            return isinstance(json.loads(current["args_buffer"]), dict)
        except (TypeError, ValueError):
            return False
    return bool(tc_delta.id) and tc_delta.id != current["id"]


def rejects_forced_tool_choice(exc: BaseException, request_kwargs: dict) -> bool:
    """Whether the endpoint refused a forced ``tool_choice="required"``.

    Some OpenAI-compatible servers only take "auto"/"none" — e.g. vLLM serving
    gpt-oss (Harmony) through the Responses API answers 501 "Only 'auto' or
    'none' tool_choice is supported". The caller then resends with "auto":
    the restricted tool list still steers the model, as on the Anthropic path
    for models that reject forcing.
    """
    if request_kwargs.get("tool_choice") != "required":
        return False
    status = getattr(exc, "status_code", None)
    if status not in (400, 422, 501):
        return False
    return "tool_choice" in str(exc).lower()


class OpenAi(LLMClient):
    # Class-level default so instances created without __init__ (test doubles
    # built via __new__) still resolve the attribute.
    temperature: Optional[float] = None
    # Sampling extensions (top_k) this endpoint rejected; never sent again.
    _rejected_sampling: tuple = ()
    # Admin-set images-per-request limit (LLMModel.config, set by the LLM
    # facade). Combined with the limit learned from the endpoint's own 400
    # (app.ai.llm.image_limit); None = no extra limit.
    max_images_per_request: Optional[int] = None

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        verify_ssl: bool = True,
        temperature: Optional[float] = None,
        default_headers: Optional[dict[str, str]] = None,
        identity_headers: Optional[IdentityHeaders] = None,
        auth: Optional[httpx.Auth] = None,
        timeout: Optional[httpx.Timeout] = None,
        prompt_cache_markers: bool = False,
        pin_egress: bool = False,
    ):
        super().__init__()
        # Claude caches only what the request marks. Behind an OpenAI-compatible
        # gateway (LiteLLM, OpenRouter) the marks ride on content blocks as
        # Anthropic's cache_control and the gateway forwards them; without them
        # every call re-bills the whole prompt at the full input rate. Off for
        # every other model: endpoints differ on whether they tolerate the field.
        self.prompt_cache_markers = prompt_cache_markers
        # No temperature is sent unless one was explicitly configured. This
        # client serves every OpenAI-COMPATIBLE endpoint (custom providers,
        # LiteLLM, vLLM, Ollama), where model ids are gateway aliases — a
        # growing set of models behind them (Claude Sonnet 5+, gpt-5, o-series)
        # rejects any temperature but their default with a 400, and no
        # name-based detection can recognize an alias.
        self.temperature = temperature
        # ``auth`` carries an httpx auth flow instead of a static key — used by
        # the Vertex provider, whose OpenAI-compatible surface authenticates
        # with a Google OAuth token that expires within the hour. Injecting it
        # per request (rather than freezing one into api_key) keeps a client
        # valid for the whole of a long agent run. The SDK still requires a
        # non-empty api_key even when the flow overwrites the header.
        # Only build an explicit http_client when something actually needs
        # one — httpx's own defaults (notably its 5s timeout, which the SDK
        # otherwise replaces with its own) must not change for existing callers.
        http_kwargs: dict[str, Any] = {}
        if not verify_ssl:
            http_kwargs["verify"] = False
        if auth is not None:
            http_kwargs["auth"] = auth
        if timeout is not None:
            http_kwargs["timeout"] = timeout

        # Identity-forwarding headers resolve per request (they can change
        # mid-run); a hook on the SDK's own default client keeps its defaults.
        sync_hooks = httpx_identity_hooks(identity_headers, is_async=False)
        async_hooks = httpx_identity_hooks(identity_headers, is_async=True)

        base_url, default_query = split_base_url_query(base_url)
        kwargs: dict[str, Any] = {"api_key": api_key, "base_url": base_url}
        if default_headers:
            kwargs["default_headers"] = default_headers
        if default_query:
            kwargs["default_query"] = default_query
        async_kwargs = dict(kwargs)
        if pin_egress:
            # Admin-configured base_url: every request is validated and pinned
            # to the checked address (app.core.egress) — closes DNS rebinding.
            kwargs["http_client"], async_kwargs["http_client"] = pinned_openai_http_clients(
                http_kwargs, sync_hooks, async_hooks)
        elif http_kwargs:
            from app.core.tls import shared_ssl_context
            plain = {"verify": shared_ssl_context(), **http_kwargs}
            kwargs["http_client"] = httpx.Client(**plain, **({"event_hooks": sync_hooks} if sync_hooks else {}))
            async_kwargs["http_client"] = httpx.AsyncClient(**plain, **({"event_hooks": async_hooks} if async_hooks else {}))
        else:
            # Always our own clients, on the process-wide TLS context: the SDK's
            # implicit ones each load the CA bundle (app.core.tls).
            from app.core.tls import shared_ssl_context
            from app.core.llm_transport import shared_transports
            tls = shared_ssl_context()
            sync_t, async_t = shared_transports(pinned=False)
            kwargs["http_client"] = DefaultHttpxClient(transport=sync_t, verify=tls, **({"event_hooks": sync_hooks} if sync_hooks else {}))
            async_kwargs["http_client"] = DefaultAsyncHttpxClient(transport=async_t, verify=tls, **({"event_hooks": async_hooks} if async_hooks else {}))
        self.client = OpenAI(**kwargs)
        self.async_client = AsyncOpenAI(**async_kwargs)

    @staticmethod
    def _build_content(prompt: str, images: Optional[list[ImageInput]] = None) -> str | list[dict[str, Any]]:
        """Build message content, either as string or multimodal content array."""
        if not images:
            return prompt.strip()

        content: list[dict[str, Any]] = [{"type": "text", "text": prompt.strip()}]
        for img in images:
            if img.source_type == "url":
                image_url = img.data
            else:
                # base64 data URL format
                image_url = f"data:{img.media_type};base64,{img.data}"
            content.append({
                "type": "image_url",
                "image_url": {"url": image_url}
            })
        return content

    def _mark_prompt_cache(self, messages: list[dict], tools: Optional[list[dict]] = None) -> None:
        """Place Anthropic cache breakpoints the way the native client does:
        the last tool and the system prompt (the run-invariant prefix, long
        TTL) and the last settled turn (5-minute TTL — it moves every
        iteration). Mutates in place; a no-op unless prompt_cache_markers."""
        if not self.prompt_cache_markers:
            return
        from app.ai.llm.clients.anthropic_client import _prefix_cache_control

        def mark(message: dict, control: dict) -> None:
            content = message.get("content")
            if isinstance(content, str) and content:
                message["content"] = [{"type": "text", "text": content, "cache_control": control}]
            elif isinstance(content, list) and content:
                content[-1] = {**content[-1], "cache_control": control}

        if tools:
            tools[-1] = {**tools[-1], "cache_control": _prefix_cache_control()}
        if messages and messages[0].get("role") == "system":
            mark(messages[0], _prefix_cache_control())
        # Everything before the final message is settled for this request.
        if len(messages) > 2 and messages[-2].get("role") != "system":
            mark(messages[-2], {"type": "ephemeral"})

    def _cap_request_images(self, model_id: str, messages: list[dict]) -> None:
        """Up-front cap: min(configured limit, limit learned from a 400)."""
        cap_openai_images(messages, min_limit(self.max_images_per_request, learned_image_limit(model_id)))

    @staticmethod
    def _image_limit_retry(model_id: str, exc: Exception, messages: list[dict]) -> bool:
        """After a 400 saying the request carried too many images: learn the
        limit, trim ``messages`` (in place) to the newest N and return True so
        the caller retries ONCE. Any other error -> False (re-raise)."""
        limit = image_limit_from_error(exc)
        if limit is None or count_openai_images(messages) <= limit:
            return False
        remember_image_limit(model_id, limit)
        cap_openai_images(messages, limit)
        return True

    def _build_chat_params(
        self,
        model_id: str,
        prompt: str,
        *,
        images: Optional[list[ImageInput]] = None,
        stream: bool = False
    ) -> dict[str, Any]:
        """
        Build parameters for OpenAI chat completions, including optional reasoning settings.

        We only pass `reasoning_effort` for models that support OpenAI's reasoning API
        to avoid API errors for non-reasoning models.
        """
        params: dict[str, Any] = {
            "messages": [
                {
                    "role": "user",
                    "content": OpenAi._build_content(prompt, images),
                }
            ],
            "model": model_id,
        }
        if self.temperature is not None:
            params["temperature"] = self.temperature

        if stream:
            params["stream"] = True
            # Ask the API to emit a final usage chunk so we record provider-reported
            # token counts instead of falling back to the char/4 estimate (which
            # undercounts dense/structured content by ~25-30%). The usage chunk
            # arrives after all content has streamed, so it adds no latency.
            params["stream_options"] = {"include_usage": True}

        # Enable medium reasoning effort for reasoning-capable models.
        # Adjust this predicate as you add/change reasoning models.
        if model_id.startswith(("o1", "o3")) or model_id in {"o1", "o3"}:
            params["reasoning_effort"] = "medium"

        return params

    def _apply_sampling_defaults(self, model_id: str, request_kwargs: dict[str, Any]) -> list:
        """The model family's recommended sampling, where the request sets none
        (see app.ai.llm.sampling). Call after the reasoning parameters."""
        return apply_sampling_defaults(
            request_kwargs,
            capability_model(self, model_id),
            configured_temperature=self.temperature,
            drop=self._rejected_sampling,
        )

    def _drop_rejected_sampling(self, exc: Exception, applied: list, request_kwargs: dict[str, Any]) -> Optional[dict]:
        """A retry request without the sampling extension ``exc`` rejects, else None."""
        name = rejected_extension(exc, applied)
        if name is None:
            return None
        logger.warning(
            "model=%s: endpoint rejected the %s sampling default; retrying without it",
            request_kwargs.get("model"), name,
        )
        self._rejected_sampling = (*self._rejected_sampling, name)
        return without_extension(request_kwargs, name)

    async def generate_image(
        self,
        model_id: str,
        prompt: str,
        *,
        size: Optional[str] = None,
        quality: Optional[str] = None,
        images: Optional[list[ImageInput]] = None,
    ) -> ImageOutput:
        """Generate an image via the OpenAI Images API (e.g. gpt-image-2.5-sunburst).

        Uses the sync SDK off-thread (mirrors how the OpenAI-compatible client
        runs elsewhere). GPT Image models return base64 (no url option), so we
        read ``b64_json`` directly. Reference ``images`` are not wired into the
        edit endpoint yet — text-to-image only for now.
        """
        params: dict[str, Any] = {"model": model_id, "prompt": prompt, "n": 1}
        if size:
            params["size"] = size
        if quality:
            params["quality"] = quality

        def _call():
            return self.client.images.generate(**params)

        response = await asyncio.to_thread(_call)

        item = response.data[0]
        b64 = getattr(item, "b64_json", None)
        if not b64:
            raise RuntimeError("Image generation returned no base64 payload")

        usage = LLMUsage()
        raw_usage = getattr(response, "usage", None)
        if raw_usage is not None:
            usage = LLMUsage(
                prompt_tokens=int(getattr(raw_usage, "input_tokens", 0) or 0),
                completion_tokens=int(getattr(raw_usage, "output_tokens", 0) or 0),
            )
        self._set_last_usage(usage)

        return ImageOutput(
            data=b64,
            media_type="image/png",
            revised_prompt=getattr(item, "revised_prompt", None),
            usage=usage,
        )

    async def transcribe(self, model_id: str, audio: bytes, *, filename: str) -> Transcription:
        """Transcribe via the OpenAI Audio API (``/audio/transcriptions``).

        The format is read from the file name's extension. The response carries
        the text, the detected languages, and usage as seconds of audio.
        """
        def _call():
            return self.client.audio.transcriptions.create(model=model_id, file=(filename, audio))

        response = await asyncio.to_thread(_call)
        usage = getattr(response, "usage", None)
        # Extra fields (gpt-transcribe's ``languages``) are not on the SDK's type.
        languages = (getattr(response, "model_extra", None) or {}).get("languages") or []
        first = languages[0] if languages else None
        return Transcription(
            text=(getattr(response, "text", "") or "").strip(),
            seconds=float(getattr(usage, "seconds", 0) or 0),
            language=first.get("code") if isinstance(first, dict) else None,
        )

    def inference(self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None,
                  system: Optional[str] = None, thinking: Optional[dict] = None) -> LLMResponse:
        """``system`` is the run-invariant half of the prompt; see LLMClient.inference.

        OpenAI-family caching is automatic on a prefix of >= 1024 tokens, and a
        system message renders at position 0, so splitting the stable half out
        is what makes a one-shot call cacheable here too — no marker to attach.
        """
        params = self._build_chat_params(model_id=model_id, prompt=prompt, images=images)
        if system:
            params["messages"] = [{"role": "system", "content": system}] + list(params["messages"])
            self._mark_prompt_cache(params["messages"])
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        # No family sampling defaults here: one-shot calls (titles, judges,
        # summaries) keep the endpoint's own sampling. They are for the agent's
        # tool-streaming turns (inference_stream_v2).
        self._cap_request_images(model_id, params["messages"])
        try:
            chat_completion = self.client.chat.completions.create(**params)
        except Exception as exc:
            if not self._image_limit_retry(model_id, exc, params["messages"]):
                raise
            chat_completion = self.client.chat.completions.create(**params)
        usage = self._extract_usage(getattr(chat_completion, "usage", None))
        self._set_last_usage(usage)
        content = chat_completion.choices[0].message.content or ""
        return LLMResponse(text=content, usage=usage)

    async def inference_stream(
        self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None, *, max_output_tokens: Optional[int] = None, thinking: Optional[dict] = None
    ) -> AsyncGenerator[str, None]:
        client = self.async_client.with_options(max_retries=0) if max_output_tokens is not None else self.async_client
        params = self._build_chat_params(model_id=model_id, prompt=prompt, images=images, stream=True)
        if max_output_tokens is not None:
            params["max_completion_tokens"] = max_output_tokens
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        # No family sampling defaults here either (see inference).
        self._cap_request_images(model_id, params["messages"])
        try:
            stream = await client.chat.completions.create(**params)
        except Exception as exc:
            if not self._image_limit_retry(model_id, exc, params["messages"]):
                raise
            stream = await client.chat.completions.create(**params)

        prompt_tokens = 0
        completion_tokens = 0
        try:
            async for chunk in stream:
                if not chunk.choices:
                    usage = self._extract_usage(getattr(chunk, "usage", None))
                    if usage.prompt_tokens or usage.completion_tokens:
                        prompt_tokens = usage.prompt_tokens or prompt_tokens
                        completion_tokens = usage.completion_tokens or completion_tokens
                    continue

                if max_output_tokens is not None and getattr(chunk.choices[0], 'finish_reason', None) == 'length':
                    raise RuntimeError('Output token limit reached')
                content = chunk.choices[0].delta.content
                if content is not None:
                    yield content

                usage = self._extract_usage(getattr(chunk, "usage", None))
                if usage.prompt_tokens or usage.completion_tokens:
                    prompt_tokens = usage.prompt_tokens or prompt_tokens
                    completion_tokens = usage.completion_tokens or completion_tokens

        finally:
            await (getattr(stream, "aclose", None) or stream.close)()
            self._set_last_usage(
                LLMUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
            )

    @staticmethod
    def _extract_usage(raw: Any) -> LLMUsage:
        if raw is None:
            return LLMUsage()
        def _as_dict(obj: Any) -> dict:
            # The SDK's usage models keep unknown fields, so a gateway's extras
            # survive model_dump() and one dict path reads every shape.
            if isinstance(obj, dict):
                return obj
            dumped = obj.model_dump() if hasattr(obj, "model_dump") else None
            if isinstance(dumped, dict):
                return dumped
            return dict(vars(obj)) if hasattr(obj, "__dict__") else {}

        raw = _as_dict(raw)

        def _sub(key: str) -> dict:
            value = raw.get(key)
            return _as_dict(value) if value is not None else {}

        # OpenAI surfaces cache hits via prompt_tokens_details.cached_tokens,
        # inside prompt_tokens. Caching is automatic on prefixes >= 1024 tokens
        # and newer models also report billed writes by TTL. A Claude gateway
        # also reports the cache write it billed — cache_creation_tokens in the
        # details, or Anthropic's own field name at the top level — and the
        # TTL split behind it.
        details = _sub("prompt_tokens_details") or _sub("input_tokens_details")
        cache_read = details.get("cached_tokens") or 0
        cache_write = (details.get("cache_creation_tokens") or details.get("cache_write_tokens")
                       or raw.get("cache_creation_input_tokens") or 0)
        ttl = details.get("cache_creation_token_details")
        ttl = _as_dict(ttl) if ttl is not None else {}
        write_1h = int(ttl.get("ephemeral_1h_input_tokens") or 0)
        write_5m = int(ttl.get("ephemeral_5m_input_tokens") or 0)
        openai_writes = _as_dict(details.get("cache_write_tokens_details"))
        write_12h = int(openai_writes.get("ttl_12h_tokens") or 0)
        if openai_writes:
            cache_write = cache_write or int(openai_writes.get("ttl_30m_tokens") or 0) + write_12h
        if cache_write and not (write_5m or write_1h or openai_writes):
            write_5m = int(cache_write)  # no TTL split: the cheaper, default TTL
        # Reasoning tokens ride inside completion_tokens and bill at the
        # output rate; tracked separately so thinking spend is attributable.
        reasoning = (_sub("completion_tokens_details") or _sub("output_tokens_details")).get("reasoning_tokens") or 0
        return LLMUsage(
            prompt_tokens=int(raw.get("prompt_tokens") or raw.get("input_tokens") or raw.get("prompt_tokens_cost") or 0),
            completion_tokens=int(raw.get("completion_tokens") or raw.get("output_tokens") or raw.get("completion_tokens_cost") or 0),
            cache_read_tokens=int(cache_read),
            cache_creation_tokens=int(cache_write),
            cache_write_5m_tokens=write_5m,
            cache_write_1h_tokens=write_1h,
            cache_write_12h_tokens=write_12h,
            reasoning_tokens=int(reasoning),
        )

    # ------------------------------------------------------------------
    # Native tool_use streaming (used by planner_v3)
    # ------------------------------------------------------------------

    @staticmethod
    def _translate_messages(messages: list[Message]) -> list[dict]:
        """Translate provider-agnostic Message list to OpenAI messages format.

        Every block type must survive. The three ways this silently lost content
        before: a turn carrying tool_result AND text emitted only the tool
        messages (the transcript sends results and the per-turn head together);
        only ``text_blocks[0]`` reached an assistant turn; and ``image`` blocks
        were unhandled in the block path, collapsing to an empty string.
        """
        out: list[dict] = []
        for msg in messages:
            if isinstance(msg.content, str):
                out.append({"role": msg.role, "content": msg.content})
                continue
            blocks = msg.content
            tool_calls = [b for b in blocks if b.get("type") == "tool_use"]
            tool_results = [b for b in blocks if b.get("type") == "tool_result"]
            text_blocks = [b for b in blocks if b.get("type") == "text"]
            image_blocks = [b for b in blocks if b.get("type") == "image"]

            # Tool results first: Chat Completions requires each `tool` message
            # to follow the assistant turn that requested it, before any new
            # user content.
            for tr in tool_results:
                content = tr.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content, default=str)
                out.append({
                    "role": "tool",
                    "tool_call_id": tr["tool_use_id"],
                    "content": content,
                })

            if tool_calls:
                oai_tool_calls = []
                for tc in tool_calls:
                    args = tc.get("input", {})
                    oai_tool_calls.append({
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(args) if not isinstance(args, str) else args,
                        },
                    })
                entry: dict = {"role": "assistant", "tool_calls": oai_tool_calls}
                text_content = "\n".join(
                    b.get("text", "") for b in text_blocks if b.get("text")
                )
                if text_content:
                    entry["content"] = text_content
                out.append(entry)
                continue

            # Remaining text / images become their own message. Emitted even
            # when tool_results were present above — that text is the per-turn
            # head and dropping it loses steering.
            content_parts: list[dict] = []
            for b in text_blocks:
                if b.get("text"):
                    content_parts.append({"type": "text", "text": b["text"]})
            for b in image_blocks:
                src = b.get("source") or {}
                if src.get("type") == "url":
                    url = src.get("url", "")
                else:
                    url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
                content_parts.append({"type": "image_url", "image_url": {"url": url}})

            if not content_parts:
                continue
            role = "user" if tool_results else msg.role
            if len(content_parts) == 1 and content_parts[0]["type"] == "text":
                out.append({"role": role, "content": content_parts[0]["text"]})
            else:
                out.append({"role": role, "content": content_parts})
        return out

    @staticmethod
    def _translate_tools(tools: list[ToolSpec]) -> list[dict]:
        # Flattened ($refs inlined, nullable unions collapsed): this client
        # serves every OpenAI-compatible endpoint, and the chat templates of
        # open-weight models behind them render the schema into the prompt
        # without resolving either construct. Same contract, so endpoints that
        # do resolve them (OpenAI, gateways in front of Claude) are unaffected.
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": flatten_tool_schema(t.input_schema),
                },
            }
            for t in tools
        ]

    @staticmethod
    def _attach_images(oai_messages: list[dict], images: list[ImageInput]) -> None:
        """Fold standalone image inputs into the conversation, in place.

        Chat Completions can only carry images on user messages — `tool`
        messages cannot. Merge into a trailing user message when there is one;
        otherwise (mid tool loop, where the tail is `tool` results) append a
        new user turn so the images reach the model instead of being dropped.
        """
        parts: list[dict] = []
        for img in images:
            if img.source_type == "url":
                url = img.data
            else:
                url = f"data:{img.media_type or 'image/png'};base64,{img.data}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        if not parts:
            return
        last = oai_messages[-1] if oai_messages else None
        if last is not None and last.get("role") == "user":
            content = last.get("content")
            if isinstance(content, str):
                content = [{"type": "text", "text": content}] if content else []
            last["content"] = content + parts
        else:
            oai_messages.append({"role": "user", "content": parts})

    async def inference_stream_v2(
        self,
        model_id: str,
        messages: list[Message],
        system: Optional[str] = None,
        tools: Optional[list[ToolSpec]] = None,
        images: Optional[list[ImageInput]] = None,
        thinking: Optional[dict] = None,
        disable_parallel_tools: bool = True,
        require_tool: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        oai_messages: list[dict] = []
        if system:
            oai_messages.append({"role": "system", "content": system})
        oai_messages.extend(self._translate_messages(messages))
        if images:
            self._attach_images(oai_messages, images)
        self._cap_request_images(model_id, oai_messages)

        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": oai_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.temperature is not None:
            request_kwargs["temperature"] = self.temperature
        if tools:
            request_kwargs["tools"] = self._translate_tools(tools)
            force = require_tool and not getattr(self, "_rejects_required_tool_choice", False)
            request_kwargs["tool_choice"] = "required" if force else "auto"
            # Restrict the response to one tool_call at a time. This is the
            # signature default only — planner_v3 passes
            # disable_parallel_tools=not parallel_tools_enabled, which is False
            # under the shipped ai_tool_concurrency=4, so the normal agent path
            # DOES get parallel calls. It applies to callers that don't go
            # through the planner. (The original rationale — "so the agent loop
            # never has to silently drop extras" — no longer holds either: the
            # loop dispatches batches and reports the tail beyond
            # BOW_AGENT_MAX_ACTIONS_PER_DECISION back as not_executed rather
            # than dropping it.) Setting also passes through
            # LiteLLM unchanged (LiteLLM honors parallel_tool_calls=False
            # for OpenAI/Anthropic/Azure backends).
            # BOW_FORCE_PARALLEL_TOOLS relaxes this (mirrors anthropic_client)
            # so the concurrent multi-tool dispatch can be exercised end-to-end.
            if os.environ.get("BOW_FORCE_PARALLEL_TOOLS", "").lower() in ("1", "true", "yes"):
                disable_parallel_tools = False
            if disable_parallel_tools:
                request_kwargs["parallel_tool_calls"] = False
        self._mark_prompt_cache(oai_messages, request_kwargs.get("tools"))
        efforts = apply_chat_reasoning(self, model_id, request_kwargs, thinking)
        sampling_applied = self._apply_sampling_defaults(model_id, request_kwargs)
        # Routes reasoning-field text and content into reasoning / visible
        # text, keeping <think> reasoning that leaks into content out of the
        # answer (see app.ai.llm.think_tags).
        router = StreamTextRouter(hold_chars=think_hold_chars(capability_model(self, model_id)))

        # tool_calls accumulator, one entry per call in arrival order:
        # {id, minted, name, args_buffer}. ``slot_by_index`` maps a stream
        # index to its CURRENT call: a server that reuses an index for a second
        # call (a new, different id under the same index) starts a new entry
        # instead of gluing both argument buffers into one unparsable call.
        open_calls: list[dict] = []
        slot_by_index: dict[int, int] = {}
        # Fallback id namespace for endpoints that return no tool-call ids.
        # Per-request, so the same index in a later turn never reuses an id an
        # earlier turn already put in the transcript.
        _call_prefix = f"call_{uuid.uuid4().hex[:8]}"
        reasoning_tokens = 0
        prompt_tokens = 0
        completion_tokens = 0
        cache_read_tokens = 0
        final_usage = LLMUsage()
        stop_reason: str | None = None
        # When the endpoint's first output arrived, held back or not.
        first_output_at: float | None = None

        try:
            stream = await create_chat_stream(self.async_client, request_kwargs, efforts)
        except Exception as exc:
            if self._image_limit_retry(model_id, exc, oai_messages):
                # One retry with the images trimmed; a second failure surfaces.
                stream = await create_chat_stream(self.async_client, request_kwargs, efforts)
            elif rejects_forced_tool_choice(exc, request_kwargs):
                self._rejects_required_tool_choice = True
                request_kwargs["tool_choice"] = "auto"
                stream = await create_chat_stream(self.async_client, request_kwargs, efforts)
            else:
                retry = self._drop_rejected_sampling(exc, sampling_applied, request_kwargs)
                if retry is None:
                    raise
                stream = await create_chat_stream(self.async_client, retry, efforts)
        async for chunk in stream:
            # Usage arrives on the final chunk (stream_options include_usage)
            usage = self._extract_usage(getattr(chunk, "usage", None))
            if usage.reasoning_tokens:
                reasoning_tokens = usage.reasoning_tokens
            if usage.prompt_tokens:
                prompt_tokens = usage.prompt_tokens
            if usage.completion_tokens:
                completion_tokens = usage.completion_tokens
            if usage.cache_read_tokens:
                cache_read_tokens = usage.cache_read_tokens
            if usage.cache_creation_tokens:
                final_usage = usage

            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            # Capture stop reason
            if choice.finish_reason:
                stop_reason = choice.finish_reason

            # Text delta
            if delta is None:
                continue
            # Compatible servers use either of these fields. Only emit text
            # actually supplied by the provider; never synthesize reasoning.
            reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            if first_output_at is None and (reasoning or delta.content or delta.tool_calls):
                first_output_at = _now()
            if isinstance(reasoning, str) and reasoning:
                for evt in router.reasoning_events(reasoning):
                    yield evt
            if delta.content:
                for evt in router.content_events(delta.content):
                    yield evt

            # Tool call deltas
            if delta.tool_calls:
                for evt in router.tool_call_events():
                    yield evt
                for tc_delta in delta.tool_calls:
                    idx = tc_delta.index
                    slot = slot_by_index.get(idx)
                    current = open_calls[slot] if slot is not None else None
                    if current is not None and _starts_new_call(current, tc_delta):
                        # Same index, but a second call. Some OpenAI-compatible
                        # servers number every parallel call 0; merging them
                        # lost the first call and broke the second's JSON.
                        current = None
                    if current is None:
                        # First chunk for this tool call — emit start event.
                        # OpenAI itself always sends an id here, but this client
                        # also serves every OpenAI-COMPATIBLE endpoint (custom
                        # providers, LiteLLM, vLLM, Ollama) and some of those
                        # issue no tool-call ids at all. That used to leave the
                        # id as "", which is survivable for a single call and
                        # not for several: parallel tool calls are on by default
                        # (ai_tool_concurrency=4), so a batch would produce N
                        # transcript parts all keyed on "" and the tool_use ->
                        # tool_result pairing on replay becomes ambiguous.
                        # Mint one instead, scoped to this request so a bare
                        # counter can't collide across replayed turns — same
                        # approach google_client uses, Gemini issuing no ids
                        # either. Minted ids count calls, not indexes, so a
                        # reused index still gets a fresh id.
                        current = {
                            "id": tc_delta.id or f"{_call_prefix}_{len(open_calls)}",
                            "minted": not tc_delta.id,
                            "name": getattr(tc_delta.function, "name", "") or "",
                            "args_buffer": "",
                        }
                        open_calls.append(current)
                        slot_by_index[idx] = len(open_calls) - 1
                        yield ToolUseStartEvent(
                            id=current["id"],
                            name=current["name"],
                        )
                    else:
                        # Update id/name if they arrive late (some models stream
                        # them). A MINTED id is kept even if a real one shows up
                        # later: the start and delta events already went out
                        # under it, and planner_v3 keys action_id_index on that
                        # value — swapping mid-stream makes the complete event
                        # miss its own action.
                        if tc_delta.id and not current["minted"]:
                            current["id"] = tc_delta.id
                        if getattr(tc_delta.function, "name", None):
                            current["name"] = tc_delta.function.name

                    fragment = getattr(tc_delta.function, "arguments", "") or ""
                    if fragment:
                        current["args_buffer"] += fragment
                        yield ToolUseInputDeltaEvent(
                            id=current["id"],
                            partial_json=fragment,
                        )

        for evt in router.finish_events():
            yield evt

        # Emit complete events for all accumulated tool calls
        for pending in open_calls:
            raw = pending["args_buffer"]
            parsed = parse_tool_call_arguments(raw, pending["name"])
            yield ToolUseCompleteEvent(
                id=pending["id"],
                name=pending["name"],
                input=parsed,
            )

        # Map OpenAI finish_reason to our vocabulary
        _stop_map = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}
        yield MessageStopEvent(
            stop_reason=_stop_map.get(stop_reason or "", "other"),
            raw_stop_reason=stop_reason,
        )

        yield UsageEvent(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=final_usage.cache_creation_tokens,
            cache_write_5m_tokens=final_usage.cache_write_5m_tokens,
            cache_write_1h_tokens=final_usage.cache_write_1h_tokens,
            cache_write_12h_tokens=final_usage.cache_write_12h_tokens,
            reasoning_tokens=reasoning_tokens,
            generation_ms=None if first_output_at is None else (_now() - first_output_at) * 1000.0,
        )
        self._set_last_usage(LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=final_usage.cache_creation_tokens,
            cache_write_5m_tokens=final_usage.cache_write_5m_tokens,
            cache_write_1h_tokens=final_usage.cache_write_1h_tokens,
            cache_write_12h_tokens=final_usage.cache_write_12h_tokens,
            reasoning_tokens=reasoning_tokens,
        ))
