import json

from app.ai.llm.reasoning import (
    claude_off_params, selected_effort, _effort_to_thinking_config,
    capability_model as _capability_model, clamp_effort, client_mode, deep_effort_max_tokens, efforts_for_client,
    merge_raw_params, raw_params_for,
)
from app.ai.llm.toolcall_args import parse_tool_call_arguments
from typing import Any, AsyncGenerator, AsyncIterator, Optional

from anthropic import Anthropic as AnthropicAPI, AsyncAnthropic
from anthropic import AnthropicVertex as AnthropicVertexAPI, AsyncAnthropicVertex
from anthropic import DefaultAsyncHttpxClient as AnthropicDefaultAsyncHttpxClient
from anthropic import DefaultHttpxClient as AnthropicDefaultHttpxClient

from app.ai.llm.header_injection import IdentityHeaders, httpx_identity_hooks

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.image_utils import normalize_image_input
from app.ai.llm.types import (
    ImageInput,
    LLMResponse,
    LLMStreamEvent,
    LLMUsage,
    Message,
    MessageStopEvent,
    ReasoningCompleteEvent,
    ReasoningDeltaEvent,
    ReasoningStartEvent,
    TextDeltaEvent,
    ToolSpec,
    ToolUseCompleteEvent,
    ToolUseInputDeltaEvent,
    ToolUseStartEvent,
    UsageEvent,
)


_STOP_REASON_MAP = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
}

def _refusal_categories(delta) -> list[str]:
    """Category a safety classifier gave for a `refusal` stop (stop_details.category).

    The pinned SDK predates stop_details, so it arrives as an extra field.
    """
    details = getattr(delta, "stop_details", None)
    if details is None:
        details = (getattr(delta, "model_extra", None) or {}).get("stop_details")
    if isinstance(details, dict):
        category = details.get("category")
    else:
        category = getattr(details, "category", None)
    return [str(category)] if category else []


# Model families that reject sampling parameters (temperature/top_p/top_k)
# with a 400. Sonnet 5 / Opus 5 / 5.5 / 5.6 / Opus 4.7 / Opus 4.8 / Fable 5 removed them
# from the API — prompting is the steering mechanism there. Older models (4.6
# and earlier) still accept temperature.
_NO_SAMPLING_PARAM_TAGS = (
    "sonnet-5",
    "opus-5",
    "opus-4-7",
    "opus-4-8",
    "fable-5",
    "mythos",
    "haiku-5",
)


def _accepts_temperature(model_id: str) -> bool:
    mid = (model_id or "").lower()
    return not any(tag in mid for tag in _NO_SAMPLING_PARAM_TAGS)


# TTL for the run-invariant cache prefix (tool catalog + system prompt).
#
# Anthropic's default ephemeral TTL is 5 minutes, measured from the START of the
# request that writes or reads the entry. Inside one agent run the planner
# iterates fast enough to keep it warm, but BETWEEN user turns a person reads the
# answer and types the next question — routinely more than 5 minutes — so the
# whole tools+system prefix (~39k tokens on a default org) was re-written at
# 1.25x on the first call of nearly every turn instead of being read back at
# 0.1x. That is a ~12x swing on the largest single block in the request.
#
# The 1-hour TTL costs 2x to write instead of 1.25x and breaks even at three
# reads of the entry; a single multi-step turn already issues more than that, and
# a cache READ refreshes the timer for free, so an active conversation keeps one
# entry alive instead of re-writing it per turn.
#
# Only the prefix gets the long TTL. The per-turn message breakpoint stays on the
# 5-minute default: it moves every iteration, so a long TTL there would pay the
# 2x write premium for an entry that is superseded seconds later. Anthropic also
# requires longer-TTL entries to appear BEFORE shorter-TTL ones, and the render
# order is tools -> system -> messages, so 1h/1h/5m is a valid ordering.
#
# BOW_PROMPT_CACHE_TTL=5m restores the previous behavior without a deploy.
def _prefix_cache_control() -> dict[str, Any]:
    import os
    ttl = (os.environ.get("BOW_PROMPT_CACHE_TTL") or "1h").strip().lower()
    if ttl in ("5m", "5min", "default", "ephemeral"):
        return {"type": "ephemeral"}
    return {"type": "ephemeral", "ttl": "1h"}


# Models that answer a forced tool_choice ("any"/"tool") with HTTP 400; see
# the catalog notes in app/models/llm_model.py. Matched as substrings, like
# _NO_SAMPLING_PARAM_TAGS, so dated or routed ids match too.
# Version-qualified: Claude Fable 5 and Claude Mythos 5 still accept forcing.
_REJECTS_FORCED_TOOL_CHOICE_TAGS = ("sonnet-5-5", "sonnet-5-6", "fable-5-1", "fable-5-2", "mythos-5-1", "mythos-5-2", "opus-5-5", "opus-5-6")


def _rejects_forced_tool_choice(model_id) -> bool:
    mid = str(model_id or "").lower()
    return any(tag in mid for tag in _REJECTS_FORCED_TOOL_CHOICE_TAGS)


class Anthropic(LLMClient):
    def __init__(self, api_key: str = None, base_url: str = None, temperature: Optional[float] = None,
                 default_headers: Optional[dict] = None, vertex: Optional[dict] = None,
                 pin_egress: bool = False,
                 identity_headers: Optional[IdentityHeaders] = None):
        super().__init__()
        # Identity-forwarding headers resolve per request via an httpx hook on
        # the SDK's own default client.
        sync_hooks = httpx_identity_hooks(identity_headers, is_async=False)
        async_hooks = httpx_identity_hooks(identity_headers, is_async=True)
        # Always our own clients, on the process-wide TLS context: the SDK's
        # implicit ones each load the CA bundle (app.core.tls).
        from app.core.tls import shared_ssl_context
        from app.core.llm_transport import shared_transports
        tls = shared_ssl_context()
        # Connections are shared by every client in the process
        # (app.core.llm_transport), so a message reuses a warm one.
        plain_sync, plain_async = shared_transports(pinned=False)
        sync_http = {"http_client": AnthropicDefaultHttpxClient(transport=plain_sync, verify=tls, **({"event_hooks": sync_hooks} if sync_hooks else {}))}
        async_http = {"http_client": AnthropicDefaultAsyncHttpxClient(transport=plain_async, verify=tls, **({"event_hooks": async_hooks} if async_hooks else {}))}
        # base_url was accepted but silently dropped here, so every caller got
        # api.anthropic.com no matter what it asked for. It is a real routing
        # input: Anthropic models hosted on Azure AI Foundry answer the same
        # Messages API under ``<resource>/anthropic/v1``.
        #
        # ``vertex`` swaps the transport for Claude models hosted on Google
        # Cloud Vertex AI: {"project_id", "region", "credentials"}. Vertex
        # speaks the same Messages API, so only client construction differs —
        # every request builder, translator and usage reader below is shared.
        # base_url is always supplied by the caller (app.ai.llm.clients.
        # vertex_auth) because the pinned SDK mis-derives the non-regional
        # endpoints; see that module for why.
        if vertex:
            client_kwargs: dict = {
                "project_id": vertex["project_id"],
                "region": vertex.get("region") or "global",
                "credentials": vertex.get("credentials"),
            }
            if base_url:
                client_kwargs["base_url"] = base_url
            if default_headers:
                client_kwargs["default_headers"] = default_headers
            self.client = AnthropicVertexAPI(**client_kwargs, **sync_http)
            self.async_client = AsyncAnthropicVertex(**client_kwargs, **async_http)
        else:
            client_kwargs = {"api_key": api_key}
            if base_url:
                client_kwargs["base_url"] = base_url
            if default_headers:
                client_kwargs["default_headers"] = default_headers
            if pin_egress:
                # Admin-configured base_url (Azure AI Foundry): validate and
                # pin every request to the checked address (app.core.egress).
                pinned_sync, pinned_async = shared_transports(pinned=True)
                self.client = AnthropicAPI(**client_kwargs, http_client=AnthropicDefaultHttpxClient(
                    transport=pinned_sync, verify=tls,
                    **({"event_hooks": sync_hooks} if sync_hooks else {})))
                self.async_client = AsyncAnthropic(**client_kwargs, http_client=AnthropicDefaultAsyncHttpxClient(
                    transport=pinned_async, verify=tls,
                    **({"event_hooks": async_hooks} if async_hooks else {})))
            else:
                self.client = AnthropicAPI(**client_kwargs, **sync_http)
                self.async_client = AsyncAnthropic(**client_kwargs, **async_http)
        self.max_tokens = 32768
        # Admin-configured override, or the historical default. Either way the
        # _accepts_temperature gate stays authoritative: model families that
        # reject sampling params never receive the parameter.
        self.temperature = 0.3 if temperature is None else temperature

    @staticmethod
    def _build_content(prompt: str, images: Optional[list[ImageInput]] = None) -> str | list[dict[str, Any]]:
        """Build message content, either as string or multimodal content array."""
        if not images:
            return prompt.strip()

        content: list[dict[str, Any]] = []
        # Anthropic recommends images before text for better performance
        for img in images:
            if img.source_type == "url":
                content.append({
                    "type": "image",
                    "source": {
                        "type": "url",
                        "url": img.data
                    }
                })
            else:
                # Last line of defense against the API's per-image byte cap —
                # sources normalize at creation, but an oversized stray must
                # shrink rather than 400 the whole request.
                img = normalize_image_input(img)
                content.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img.media_type,
                        "data": img.data
                    }
                })
        content.append({"type": "text", "text": prompt.strip()})
        return content

    def _apply_reasoning(self, model_id, request_kwargs, thinking, streaming=False):
        # Extended thinking. The installed Anthropic SDK (<=0.40.0) doesn't
        # expose `thinking` as a top-level kwarg, but the API server does
        # accept it — pass via `extra_body` so it's appended to the request
        # JSON. We also default display="summarized" so the UI gets readable
        # text (Opus 4.7+ defaults to "omitted" otherwise). Anthropic requires
        # the default temperature when thinking is on, so drop ours entirely
        # (omitting it is valid on every model).
        # An omitted setting preserves provider defaults; explicit off is
        # translated separately and must never become an enabled budget.
        capability_model = _capability_model(self, model_id)
        mode = client_mode(self)
        if mode == "off":
            thinking = None
        requested = selected_effort(thinking) if thinking else None
        if requested and mode == "custom":
            # Custom mode: the admin's raw fields ARE the reasoning request.
            extra_body = merge_raw_params(dict(request_kwargs.pop("extra_body", {}) or {}),
                                          raw_params_for(self, requested, clamp_effort(requested, efforts_for_client(self, model_id))),
                                          passthrough_key=None)
            request_kwargs["extra_body"] = extra_body
            if "thinking" in extra_body:
                request_kwargs.pop("temperature", None)
        elif requested == "off":
            extra_body = dict(request_kwargs.pop("extra_body", {}) or {})
            extra_body.update(claude_off_params(capability_model))
            merge_raw_params(extra_body, raw_params_for(self, requested, None), passthrough_key=None)
            if extra_body:
                request_kwargs["extra_body"] = extra_body
                request_kwargs.pop("temperature", None)
        elif thinking:
            t = dict(thinking)
            effort = clamp_effort(requested, efforts_for_client(self, model_id)) or requested
            # Re-map for the actual client model, including routed/fallback
            # models; the planner may have built a budget for another family.
            mapped = _effort_to_thinking_config(effort, capability_model)
            if mapped and ((thinking or {}).get("effort") or mapped.get("type") == "adaptive"):
                t.update(mapped)
                if mapped.get("type") == "adaptive":
                    t.pop("budget_tokens", None)
            t.pop("effort", None)
            t.setdefault("display", "summarized")
            extra_body = dict(request_kwargs.pop("extra_body", {}) or {})
            extra_body["thinking"] = t
            if effort and t.get("type") == "adaptive":
                extra_body["output_config"] = {"effort": effort}
            if requested:
                merge_raw_params(extra_body, raw_params_for(self, requested, effort), passthrough_key=None)
            request_kwargs["extra_body"] = extra_body
            request_kwargs.pop("temperature", None)
            # max_tokens must exceed budget_tokens; bump if needed.
            budget = int((extra_body.get("thinking") or {}).get("budget_tokens") or 0)
            if budget and request_kwargs.get("max_tokens", 0) <= budget:
                request_kwargs["max_tokens"] = budget + 4096
            # Adaptive thinking shares max_tokens with the reply. Above "high"
            # the default limit can be used up before a tool call or any text
            # is written, so those levels get more room. Streaming only: a
            # one-shot request that large would outlive the HTTP timeout.
            if streaming and t.get("type") == "adaptive":
                deep = deep_effort_max_tokens(effort, getattr(self, "max_output_tokens", None))
                if deep and request_kwargs.get("max_tokens", 0) < deep:
                    request_kwargs["max_tokens"] = deep


    def inference(self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None,
                  system: Optional[str] = None, thinking: Optional[dict] = None) -> LLMResponse:
        kwargs: dict[str, Any] = {}
        if _accepts_temperature(model_id):
            kwargs["temperature"] = self.temperature
        if system:
            # Same breakpoint the streaming path puts on its system block. A
            # one-shot call that keeps its whole prompt in one user message can
            # never cache — there is no stable prefix to mark — so callers that
            # split off their invariant half get the read rate from here on.
            kwargs["system"] = [
                {"type": "text", "text": system, "cache_control": _prefix_cache_control()},
            ]
        kwargs["max_tokens"] = self.max_tokens
        self._apply_reasoning(model_id, kwargs, thinking)
        message = self.client.messages.create(
            model=model_id,
            messages=[
                {
                    "role": "user",
                    "content": self._build_content(prompt, images),
                }
            ],
            **kwargs,
        )
        usage = self._extract_usage(getattr(message, "usage", None))
        self._set_last_usage(usage)
        # Join ALL text blocks — models that emit a thinking block first
        # (e.g. Sonnet 5 on complex prompts) put the answer in content[1+],
        # and reading only content[0] silently returns "".
        text = "".join(
            block.text
            for block in (message.content or [])
            if getattr(block, "type", "") == "text" and getattr(block, "text", None)
        )
        return LLMResponse(text=text, usage=usage)

    async def inference_stream(
        self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None, *, max_output_tokens: Optional[int] = None, thinking: Optional[dict] = None
    ) -> AsyncGenerator[str, None]:
        kwargs: dict[str, Any] = {}
        if _accepts_temperature(model_id):
            kwargs["temperature"] = self.temperature
        client = self.async_client.with_options(max_retries=0) if max_output_tokens is not None else self.async_client
        kwargs["max_tokens"] = min(self.max_tokens, max_output_tokens) if max_output_tokens is not None else self.max_tokens
        self._apply_reasoning(model_id, kwargs, thinking, streaming=True)
        if max_output_tokens is not None:
            kwargs["max_tokens"] = min(kwargs["max_tokens"], max_output_tokens)
        stream = await client.messages.create(
            model=model_id,
            messages=[
                {
                    "role": "user",
                    "content": self._build_content(prompt, images),
                }
            ],
            stream=True,
            **kwargs,
        )

        prompt_tokens = 0
        completion_tokens = 0
        try:
            async for chunk in stream:
                if max_output_tokens is not None and getattr(getattr(chunk, "delta", None), "stop_reason", None) == "max_tokens":
                    raise ValueError("Model output limit reached")
                if chunk.type == "content_block_delta" and getattr(chunk.delta, "text", None):
                    yield chunk.delta.text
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
        """Read one usage object, including the per-TTL cache-write split.

        ``usage.cache_creation`` breaks cache_creation_input_tokens down into
        ``ephemeral_5m_input_tokens`` / ``ephemeral_1h_input_tokens``. Those are
        what the two write rates (1.25x / 2x) apply to, so the billed rate comes
        from the provider's own answer rather than from whichever TTL we asked
        for — the two diverge whenever a request READS an entry written under a
        different TTL, and a config-derived guess is silently wrong there.

        When the field is absent (older API surface, or a gateway that drops
        it), the whole write is attributed to the 5-minute TTL: that matches the
        API default and never over-bills.
        """
        if raw is None:
            return LLMUsage()

        def _split(creation_obj, total: int) -> tuple[int, int]:
            """(5m, 1h) when the provider broke the write down, else (0, 0).

            Absent breakdown must NOT be reported as "all 5-minute" here. The
            stream repeats cache_creation_input_tokens on message_delta without
            repeating the breakdown, so returning the total as 5m would clobber
            the correct split already read from message_start and silently
            re-price a 1-hour write at 1.25x. The "unattributed writes bill at
            the 5-minute rate" fallback belongs once at the end of the stream,
            where it can see whether any breakdown ever arrived.
            """
            if creation_obj is None:
                return 0, 0
            if isinstance(creation_obj, dict):
                m5 = creation_obj.get("ephemeral_5m_input_tokens")
                h1 = creation_obj.get("ephemeral_1h_input_tokens")
            else:
                m5 = getattr(creation_obj, "ephemeral_5m_input_tokens", None)
                h1 = getattr(creation_obj, "ephemeral_1h_input_tokens", None)
            if m5 is None and h1 is None:
                return 0, 0
            return int(m5 or 0), int(h1 or 0)

        if isinstance(raw, dict):
            total_write = int(raw.get("cache_creation_input_tokens", 0) or 0)
            w5, w1 = _split(raw.get("cache_creation"), total_write)
            return LLMUsage(
                prompt_tokens=int(raw.get("input_tokens", 0) or 0),
                completion_tokens=int(raw.get("output_tokens", 0) or 0),
                cache_read_tokens=int(raw.get("cache_read_input_tokens", 0) or 0),
                cache_creation_tokens=total_write,
                cache_write_5m_tokens=w5,
                cache_write_1h_tokens=w1,
            )
        total_write = int(getattr(raw, "cache_creation_input_tokens", 0) or 0)
        w5, w1 = _split(getattr(raw, "cache_creation", None), total_write)
        return LLMUsage(
            prompt_tokens=int(getattr(raw, "input_tokens", 0) or 0),
            completion_tokens=int(getattr(raw, "output_tokens", 0) or 0),
            cache_read_tokens=int(getattr(raw, "cache_read_input_tokens", 0) or 0),
            cache_creation_tokens=total_write,
            cache_write_5m_tokens=w5,
            cache_write_1h_tokens=w1,
        )

    async def test_connection(self):
        return True

    # ------------------------------------------------------------------
    # Native tool_use streaming (used by planner_v3)
    # ------------------------------------------------------------------

    @staticmethod
    def _translate_messages(messages: list[Message]) -> list[dict]:
        """Translate provider-agnostic Message list to Anthropic messages format.

        Plain string content becomes [{"type": "text", "text": ...}].
        List content blocks pass through after type-specific translation.
        """
        out: list[dict] = []
        for msg in messages:
            if isinstance(msg.content, str):
                out.append({"role": msg.role, "content": msg.content})
                continue

            blocks: list[dict] = []
            for blk in msg.content:
                btype = blk.get("type")
                if btype == "text":
                    blocks.append({"type": "text", "text": blk.get("text", "")})
                elif btype == "tool_use":
                    blocks.append({
                        "type": "tool_use",
                        "id": blk["id"],
                        "name": blk["name"],
                        "input": blk.get("input", {}),
                    })
                elif btype == "tool_result":
                    content = blk.get("content", "")
                    if isinstance(content, str):
                        rendered = content
                    else:
                        rendered = json.dumps(content, default=str)
                    entry: dict = {
                        "type": "tool_result",
                        "tool_use_id": blk["tool_use_id"],
                        "content": rendered,
                    }
                    if blk.get("is_error"):
                        entry["is_error"] = True
                    blocks.append(entry)
                elif btype == "image":
                    src = blk.get("source") or {}
                    blocks.append({"type": "image", "source": src})
                else:
                    # Unknown block type — pass through as text fallback
                    blocks.append({"type": "text", "text": json.dumps(blk, default=str)})
            out.append({"role": msg.role, "content": blocks})
        return out

    @staticmethod
    def _fold_images(msgs: list[dict], images: list[ImageInput]) -> None:
        """Build image blocks from the ``images`` argument and attach them.

        Shrinks any base64 image that would breach the API's per-image byte
        cap — sources normalize at creation, but an oversized stray must
        degrade, not 400 the whole request — then delegates placement to
        ``_attach_images``.
        """
        image_blocks: list[dict] = []
        for img in images:
            if img.source_type == "url":
                image_blocks.append({"type": "image", "source": {"type": "url", "url": img.data}})
            else:
                img = normalize_image_input(img)
                image_blocks.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": img.media_type, "data": img.data},
                })
        if image_blocks:
            Anthropic._attach_images(msgs, image_blocks)

    @staticmethod
    def _attach_images(msgs: list[dict], image_blocks: list[dict]) -> None:
        """Fold standalone image inputs into the last user turn, in place.

        tool_result blocks must stay first in the user message that answers a
        tool_use — the API rejects the request ("tool_use ids were found
        without tool_result blocks immediately after") when any other block
        precedes them. Images therefore land after the tool results, but ahead
        of plain text (Anthropic recommends images before text).
        """
        if msgs and msgs[-1]["role"] == "user":
            last = msgs[-1]
            if isinstance(last["content"], str):
                last["content"] = [{"type": "text", "text": last["content"]}]
            results = [b for b in last["content"] if b.get("type") == "tool_result"]
            rest = [b for b in last["content"] if b.get("type") != "tool_result"]
            last["content"] = results + image_blocks + rest
        else:
            msgs.append({"role": "user", "content": image_blocks})

    @staticmethod
    def _translate_tools(tools: list[ToolSpec]) -> list[dict]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
            }
            for t in tools
        ]

    async def inference_stream_v2(
        self,
        model_id: str,
        messages: list[Message],
        system: Optional[str] = None,
        tools: Optional[list[ToolSpec]] = None,
        images: Optional[list[ImageInput]] = None,
        enable_cache: bool = True,
        thinking: Optional[dict] = None,
        disable_parallel_tools: bool = True,
        require_tool: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        # If images supplied, attach them to the last user message as image blocks.
        # (Most callers will embed images directly in messages; this is a back-compat path.)
        msgs = self._translate_messages(messages)
        if images:
            self._fold_images(msgs, images)

        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": msgs,
            "max_tokens": self.max_tokens,
            "stream": True,
        }
        # Sonnet 5 / Opus 4.7+ / Fable 5 reject temperature with a 400 —
        # only send it to models that still accept sampling params.
        if _accepts_temperature(model_id):
            request_kwargs["temperature"] = self.temperature

        self._apply_reasoning(model_id, request_kwargs, thinking, streaming=True)

        # Prompt caching. Historically only system + tools were marked, so
        # everything in `messages` — the static context (instructions, schemas,
        # files, resources, conversation) and every replayed tool result — was
        # re-prefilled on every iteration. On the transcript path the leading
        # turns ARE byte-stable for the run, so a third breakpoint goes on the
        # last settled turn: Anthropic caches up to and including the marked
        # block, and only the newest turn (fresh results + the volatile head)
        # falls outside it.
        #
        # Anthropic allows at most 4 breakpoints, so this uses the third and
        # leaves one spare.
        if enable_cache and len(msgs) > 2:
            # Everything except the final turn is settled: prior steps do not
            # change once their results are recorded.
            boundary = msgs[-2]
            content = boundary.get("content")
            if isinstance(content, str):
                boundary["content"] = [
                    {"type": "text", "text": content,
                     "cache_control": {"type": "ephemeral"}}
                ]
            elif isinstance(content, list) and content:
                content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}

        if system:
            if enable_cache:
                request_kwargs["system"] = [
                    {"type": "text", "text": system, "cache_control": _prefix_cache_control()},
                ]
            else:
                request_kwargs["system"] = system
        if tools:
            translated = self._translate_tools(tools)
            if enable_cache and translated:
                # Put the breakpoint on the LAST tool — Anthropic caches everything
                # up to and including the marked block.
                translated[-1] = {**translated[-1], "cache_control": _prefix_cache_control()}
            request_kwargs["tools"] = translated
            # Force-disable parallel tool_use at the API level. The model is
            # capable of emitting multiple tool_use blocks in one response,
            # which our agent loop currently dispatches one-at-a-time —
            # silently dropping the rest. This flag tells Anthropic to
            # restrict the response to at most ONE tool_use block.
            # SDK 0.40 doesn't expose disable_parallel_tool_use as a typed
            # field on tool_choice, so route via extra_body which is appended
            # to the request JSON unchanged.
            # TEMP debug toggle: BOW_FORCE_PARALLEL_TOOLS=true overrides the
            # caller's request and lets the model emit multiple tool_use
            # blocks in one response. Used to exercise the multi-tool
            # dispatch loop in agent_v2 without changing default behavior.
            import os as _os_for_parallel_dbg
            if _os_for_parallel_dbg.environ.get("BOW_FORCE_PARALLEL_TOOLS", "").lower() in ("1", "true", "yes"):
                disable_parallel_tools = False
            # require_tool: the model must call one of the offered tools (forced
            # build); "any" is incompatible with extended thinking, which the
            # caller turns off for that call. Some models reject a forced
            # tool_choice outright (HTTP 400): they get the offered tools with
            # "auto", so the restricted list still steers them.
            force = require_tool and not _rejects_forced_tool_choice(model_id)
            if disable_parallel_tools or force:
                _eb = dict(request_kwargs.pop("extra_body", {}) or {})
                _eb["tool_choice"] = {"type": "any" if force else "auto", "disable_parallel_tool_use": bool(disable_parallel_tools)}
                request_kwargs["extra_body"] = _eb

        # Per-tool-call accumulators keyed by content_block index
        # value: {"id": str, "name": str, "input_buffer": str}
        open_tool_blocks: dict[int, dict] = {}

        # Per-thinking-block accumulators keyed by content_block index.
        # Anthropic streams thinking blocks BEFORE text/tool_use blocks.
        # value: {"text_buffer": str, "signature": Optional[str]}
        open_thinking_blocks: dict[int, dict] = {}

        prompt_tokens = 0
        completion_tokens = 0
        cache_read_tokens = 0
        cache_creation_tokens = 0
        cache_write_5m_tokens = 0
        cache_write_1h_tokens = 0


        stream = await self.async_client.messages.create(**request_kwargs)

        async for chunk in stream:
            ctype = getattr(chunk, "type", None)

            if ctype == "message_start":
                usage = self._extract_usage(getattr(getattr(chunk, "message", None), "usage", None))
                if usage.prompt_tokens or usage.completion_tokens:
                    prompt_tokens = usage.prompt_tokens or prompt_tokens
                    completion_tokens = usage.completion_tokens or completion_tokens
                if usage.cache_read_tokens:
                    cache_read_tokens = usage.cache_read_tokens
                if usage.cache_creation_tokens:
                    cache_creation_tokens = usage.cache_creation_tokens
                if usage.cache_write_5m_tokens or usage.cache_write_1h_tokens:
                    cache_write_5m_tokens = usage.cache_write_5m_tokens
                    cache_write_1h_tokens = usage.cache_write_1h_tokens
                continue

            if ctype == "content_block_start":
                idx = getattr(chunk, "index", None)
                blk = getattr(chunk, "content_block", None)
                if blk is None:
                    continue
                btype = getattr(blk, "type", None)
                if btype == "tool_use":
                    open_tool_blocks[idx] = {
                        "id": getattr(blk, "id", "") or "",
                        "name": getattr(blk, "name", "") or "",
                        "input_buffer": "",
                    }
                    yield ToolUseStartEvent(
                        id=open_tool_blocks[idx]["id"],
                        name=open_tool_blocks[idx]["name"],
                    )
                elif btype == "thinking":
                    open_thinking_blocks[idx] = {"text_buffer": "", "signature": None}
                    yield ReasoningStartEvent()
                # text blocks: nothing to emit at start; deltas will fire
                continue

            if ctype == "content_block_delta":
                idx = getattr(chunk, "index", None)
                delta = getattr(chunk, "delta", None)
                if delta is None:
                    continue
                dtype = getattr(delta, "type", None)
                if dtype == "text_delta":
                    text = getattr(delta, "text", "") or ""
                    if text:
                        yield TextDeltaEvent(text=text)
                elif dtype == "input_json_delta":
                    fragment = getattr(delta, "partial_json", "") or ""
                    if idx in open_tool_blocks and fragment:
                        open_tool_blocks[idx]["input_buffer"] += fragment
                        yield ToolUseInputDeltaEvent(
                            id=open_tool_blocks[idx]["id"],
                            partial_json=fragment,
                        )
                elif dtype == "thinking_delta":
                    text = getattr(delta, "thinking", "") or ""
                    if idx in open_thinking_blocks and text:
                        open_thinking_blocks[idx]["text_buffer"] += text
                        yield ReasoningDeltaEvent(text=text)
                elif dtype == "signature_delta":
                    # Signature arrives as a delta on the thinking block
                    sig = getattr(delta, "signature", "") or ""
                    if idx in open_thinking_blocks and sig:
                        open_thinking_blocks[idx]["signature"] = sig
                continue

            if ctype == "content_block_stop":
                idx = getattr(chunk, "index", None)
                if idx in open_tool_blocks:
                    pending = open_tool_blocks.pop(idx)
                    raw = pending["input_buffer"]
                    parsed = parse_tool_call_arguments(raw, pending["name"])
                    yield ToolUseCompleteEvent(
                        id=pending["id"],
                        name=pending["name"],
                        input=parsed,
                    )
                elif idx in open_thinking_blocks:
                    pending = open_thinking_blocks.pop(idx)
                    yield ReasoningCompleteEvent(
                        text=pending["text_buffer"],
                        signature=pending.get("signature"),
                    )
                continue

            if ctype == "message_delta":
                # Stop reason and final usage delta arrive here
                delta = getattr(chunk, "delta", None)
                stop_reason = getattr(delta, "stop_reason", None) if delta else None
                usage = self._extract_usage(getattr(chunk, "usage", None))
                if usage.prompt_tokens or usage.completion_tokens:
                    prompt_tokens = usage.prompt_tokens or prompt_tokens
                    completion_tokens = usage.completion_tokens or completion_tokens
                if usage.cache_read_tokens:
                    cache_read_tokens = usage.cache_read_tokens
                if usage.cache_creation_tokens:
                    cache_creation_tokens = usage.cache_creation_tokens
                if usage.cache_write_5m_tokens or usage.cache_write_1h_tokens:
                    cache_write_5m_tokens = usage.cache_write_5m_tokens
                    cache_write_1h_tokens = usage.cache_write_1h_tokens
                if stop_reason:
                    yield MessageStopEvent(
                        stop_reason=_STOP_REASON_MAP.get(stop_reason, "other"),
                        raw_stop_reason=stop_reason,
                        content_filter_categories=_refusal_categories(delta) if stop_reason == "refusal" else [],
                    )
                continue

            if ctype == "message_stop":
                # Some SDKs emit this terminator without a stop_reason; ignore.
                continue


        # Emit final usage event after the stream ends
        # A write with no TTL breakdown (older surface, or a gateway that drops
        # the field) is attributed to the 5-minute TTL — the API default, and
        # the rate that never over-bills.
        if cache_creation_tokens and not (cache_write_5m_tokens or cache_write_1h_tokens):
            cache_write_5m_tokens = cache_creation_tokens
        yield UsageEvent(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_write_5m_tokens=cache_write_5m_tokens,
            cache_write_1h_tokens=cache_write_1h_tokens,
        )
        self._set_last_usage(
            LLMUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                cache_write_5m_tokens=cache_write_5m_tokens,
                cache_write_1h_tokens=cache_write_1h_tokens,
            )
        )