import asyncio
import json

from app.ai.llm.pricing import is_gpt62_chat
from app.ai.llm.reasoning import (
    capability_model, clamp_effort, client_mode, client_reasons, efforts_for_client,
    merge_raw_params, off_effort_for_client, raw_params_for, selected_effort, supports_openai_summary,
)
from app.ai.llm.clients.openai_client import OpenAi, rejects_forced_tool_choice
from app.ai.llm.clients.chat_effort import apply_chat_reasoning
from app.ai.llm.toolcall_args import parse_tool_call_arguments
import os
from typing import AsyncGenerator, AsyncIterator, Any, Optional

from openai import AsyncAzureOpenAI, AsyncOpenAI, AzureOpenAI, DefaultAsyncHttpxClient, DefaultHttpxClient, OpenAI

from app.ai.llm.header_injection import IdentityHeaders, httpx_identity_hooks

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.types import (
    ImageInput,
    ImageOutput,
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
    WebSearchCompleteEvent,
    WebSearchResultEvent,
    WebSearchStartEvent,
)


def _filtered_categories(content_filters: Any) -> list[str]:
    """Categories Azure marked ``filtered`` in a response's ``content_filters``.

    Azure adds ``content_filters`` (a list of ``{"content_filter_results":
    {"jailbreak": {"detected": true, "filtered": true}, ...}}``) to a response
    its filter cut. The SDK may hand it over as plain dicts or as objects.
    """
    def _get(obj: Any, key: str) -> Any:
        return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

    found: list[str] = []
    for entry in content_filters or []:
        results = _get(entry, "content_filter_results")
        if results is not None and not isinstance(results, dict):
            results = results.model_dump() if hasattr(results, "model_dump") else vars(results)
        for name, result in (results or {}).items():
            if _get(result, "filtered") and name not in found:
                found.append(name)
    return found


# Oldest dated api-version whose deployment-scoped surface serves /responses.
_RESPONSES_MIN_API_VERSION = "2025-03-01-preview"


class OpenAIResponsesClient(LLMClient):
    """
    OpenAI Responses API client.

    Used for the main 'openai' provider. Supports native reasoning content
    streaming (reasoning_effort) and full conversation history via input[].
    Custom/compatible endpoints continue to use OpenAiClient (Chat Completions).

    `base_url` lets this same client target an OpenAI-compatible Responses
    endpoint — notably Azure OpenAI's v1 surface
    (``https://<resource>.openai.azure.com/openai/v1/``), which serves the
    Responses API (and the native ``web_search`` tool) using the plain OpenAI
    client rather than the AzureOpenAI/Chat-Completions client.

    `enable_web_search` turns on the provider-executed ``{"type": "web_search"}``
    server tool. Results stream back inline (web_search_call items + url_citation
    annotations) and never pass through our ToolRunner.
    """

    # Class-level default so instances created without __init__ (test doubles
    # built via __new__) still resolve the attribute.
    temperature: Optional[float] = None

    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        enable_web_search: bool = False,
        temperature: Optional[float] = None,
        default_headers: Optional[dict[str, Any]] = None,
        verify_ssl: bool = True,
        pin_egress: bool = False,
        identity_headers: Optional[IdentityHeaders] = None,
        azure_api_version: Optional[str] = None,
        azure_responses_api_version: Optional[str] = None,
    ):
        super().__init__()
        client_kwargs: dict[str, Any] = {"api_key": api_key}
        # An Azure API gateway serving the dated surface: the Azure SDK client
        # (a drop-in subclass) adds ?api-version= to every call, sends the key
        # as api-key, and routes plain-prompt Chat Completions to
        # /deployments/{name}, while Responses stays at <base_url>/responses.
        # azure_api_version is the gateway's own version (every call but
        # Responses); azure_responses_api_version overrides it on Responses
        # calls, and None there means the gateway's version predates Responses.
        self._azure_mode = azure_api_version is not None
        self._azure_responses_api_version = azure_responses_api_version
        self._azure_api_version = azure_api_version
        sdk, async_sdk = (OpenAI, AsyncOpenAI) if azure_api_version is None else (AzureOpenAI, AsyncAzureOpenAI)
        if azure_api_version is not None:
            client_kwargs["api_version"] = azure_api_version
        if base_url:
            from app.ai.llm.clients.openai_client import split_base_url_query

            base_url, default_query = split_base_url_query(base_url)
            client_kwargs["base_url"] = base_url
            if default_query:
                client_kwargs["default_query"] = default_query
        if default_headers:
            client_kwargs["default_headers"] = default_headers
        # SSL verification stays on by default. It is only relaxed when an admin
        # explicitly sets verify_ssl=False on a custom OpenAI-compatible provider
        # (e.g. an internal gateway with a self-signed cert); the flag is plumbed
        # through provider.additional_config in llm.py. Mirror the sibling
        # OpenAi (Chat Completions) client: build an http_client only when we
        # actually need to override a default, so the secure path keeps the SDK's
        # own httpx defaults untouched.
        # Identity-forwarding headers resolve per request via an httpx hook.
        sync_hooks = httpx_identity_hooks(identity_headers, is_async=False)
        async_hooks = httpx_identity_hooks(identity_headers, is_async=True)
        if pin_egress:
            from app.ai.llm.clients.openai_client import pinned_openai_http_clients

            sync_http, async_http = pinned_openai_http_clients(
                {} if verify_ssl else {"verify": False}, sync_hooks, async_hooks)
            self.client = sdk(**client_kwargs, http_client=sync_http)
            self.async_client = async_sdk(**client_kwargs, http_client=async_http)
        elif not verify_ssl:
            import httpx
            http_kwargs: dict[str, Any] = {"verify": False}
            self.client = sdk(**client_kwargs, http_client=httpx.Client(
                **http_kwargs, **({"event_hooks": sync_hooks} if sync_hooks else {})))
            self.async_client = async_sdk(**client_kwargs, http_client=httpx.AsyncClient(
                **http_kwargs, **({"event_hooks": async_hooks} if async_hooks else {})))
        else:
            # Always our own clients, on the process-wide TLS context (app.core.tls).
            from app.core.tls import shared_ssl_context
            from app.core.llm_transport import shared_transports
            tls = shared_ssl_context()
            sync_t, async_t = shared_transports(pinned=False)
            self.client = sdk(**client_kwargs, http_client=DefaultHttpxClient(
                transport=sync_t, verify=tls, **({"event_hooks": sync_hooks} if sync_hooks else {})))
            self.async_client = async_sdk(**client_kwargs, http_client=DefaultAsyncHttpxClient(
                transport=async_t, verify=tls, **({"event_hooks": async_hooks} if async_hooks else {})))
        self.enable_web_search = enable_web_search
        # Admin-configured override; None keeps each path's historical default
        # (the legacy Chat Completions helpers send 0.3/1.0, the Responses path
        # sends nothing).
        self.temperature = temperature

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

        Image generation is a separate endpoint from the Responses API, so this
        mirrors the OpenAi client's implementation exactly.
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

    @staticmethod
    def _build_chat_content(prompt: str, images: Optional[list[ImageInput]] = None):
        if not images:
            return prompt.strip()
        content: list[dict] = [{"type": "text", "text": prompt.strip()}]
        for img in images:
            url = img.data if img.source_type == "url" else f"data:{img.media_type};base64,{img.data}"
            content.append({"type": "image_url", "image_url": {"url": url}})
        return content

    def inference(self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None,
                  system: Optional[str] = None, thinking: Optional[dict] = None) -> LLMResponse:
        """``system`` is the run-invariant half of the prompt; see LLMClient.inference.

        OpenAI-family caching is automatic on a prefix of >= 1024 tokens, and a
        system message renders at position 0, so splitting the stable half out
        is what makes a one-shot call cacheable here too — no marker to attach.
        """
        temperature = self.temperature if self.temperature is not None else (1.0 if "gpt-5" in model_id else 0.3)
        _msgs = [{"role": "user", "content": self._build_chat_content(prompt, images)}]
        if system:
            _msgs = [{"role": "system", "content": system}] + _msgs
        params = {"model": model_id, "messages": _msgs}
        if not model_id.startswith("gpt-6"):
            params["temperature"] = temperature
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        chat_completion = self.client.chat.completions.create(**params)
        content = chat_completion.choices[0].message.content or ""
        usage_raw = getattr(chat_completion, "usage", None)
        usage = OpenAi._extract_usage(usage_raw)
        self._set_last_usage(usage)
        return LLMResponse(text=content, usage=usage)

    async def inference_stream(
        self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None, *, max_output_tokens: Optional[int] = None, thinking: Optional[dict] = None
    ) -> AsyncGenerator[str, None]:
        temperature = self.temperature if self.temperature is not None else (1.0 if "gpt-5" in model_id else 0.3)
        client = self.async_client.with_options(max_retries=0) if max_output_tokens is not None else self.async_client
        params = {"model": model_id, "messages": [{"role": "user", "content": self._build_chat_content(prompt, images)}],
                  "stream": True, "stream_options": {"include_usage": True}}
        if not model_id.startswith("gpt-6"):
            params["temperature"] = temperature
        if max_output_tokens is not None:
            params["max_completion_tokens"] = max_output_tokens
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        stream = await client.chat.completions.create(**params)

        usage = LLMUsage()
        try:
            async for chunk in stream:
                if getattr(chunk, "usage", None) is not None:
                    usage = OpenAi._extract_usage(chunk.usage)
                if not chunk.choices:
                    continue
                if max_output_tokens is not None and getattr(chunk.choices[0], "finish_reason", None) == "length":
                    raise ValueError("Model output limit reached")
                content = chunk.choices[0].delta.content
                if content:
                    yield content
        finally:
            await (getattr(stream, "aclose", None) or stream.close)()
            self._set_last_usage(usage)

    @staticmethod
    def _translate_messages(messages: list[Message]) -> list[dict]:
        """Translate provider-agnostic Messages to Responses API input items."""
        out: list[dict] = []
        for msg in messages:
            role = msg.role  # "user" or "assistant"

            if isinstance(msg.content, str):
                out.append({"type": "message", "role": role, "content": msg.content})
                continue

            blocks = msg.content
            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            tool_results = [b for b in blocks if b.get("type") == "tool_result"]
            text_blocks = [b for b in blocks if b.get("type") == "text"]

            image_blocks = [b for b in blocks if b.get("type") == "image"]

            # function_call_output items come first so each result follows the
            # call that produced it.
            for tr in tool_results:
                content = tr.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content, default=str)
                out.append({
                    "type": "function_call_output",
                    "call_id": tr["tool_use_id"],
                    "output": content,
                })

            if tool_uses:
                if text_blocks:
                    text = "\n".join(b.get("text", "") for b in text_blocks if b.get("text"))
                    if text.strip():
                        out.append({"type": "message", "role": "assistant", "content": text})
                for tc in tool_uses:
                    args = tc.get("input", {})
                    out.append({
                        "type": "function_call",
                        "call_id": tc["id"],
                        "name": tc["name"],
                        "arguments": json.dumps(args) if not isinstance(args, str) else args,
                    })
                continue

            # Text and images become their own message item — including when
            # tool_results were emitted above (that text is the per-turn head;
            # dropping it silently loses steering), and including images, which
            # the block path ignored entirely so a screenshot-bearing tool
            # result never reached a vision model.
            content_parts: list[dict] = []
            for b in text_blocks:
                if b.get("text"):
                    content_parts.append({"type": "input_text", "text": b["text"]})
            for b in image_blocks:
                src = b.get("source") or {}
                if src.get("type") == "url":
                    url = src.get("url", "")
                else:
                    url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
                content_parts.append({"type": "input_image", "image_url": url, "detail": "auto"})

            if not content_parts:
                continue
            item_role = "user" if tool_results else role
            if len(content_parts) == 1 and content_parts[0]["type"] == "input_text":
                out.append({"type": "message", "role": item_role, "content": content_parts[0]["text"]})
            else:
                out.append({"type": "message", "role": item_role, "content": content_parts})
        return out

    @staticmethod
    def _attach_images(items: list[dict], images: list[ImageInput]) -> None:
        """Fold standalone image inputs into the input items, in place.

        Images can only ride on user message items — not on function_call_output
        items. Merge into a trailing user message when there is one; otherwise
        (mid tool loop, where the tail is tool results) append a new user
        message so the images reach the model instead of being dropped.
        """
        parts: list[dict] = []
        for img in images:
            url = img.data if img.source_type == "url" else f"data:{img.media_type or 'image/png'};base64,{img.data}"
            parts.append({"type": "input_image", "image_url": url, "detail": "auto"})
        if not parts:
            return
        last = items[-1] if items else None
        if last is not None and last.get("type") == "message" and last.get("role") == "user":
            content = last.get("content")
            if isinstance(content, str):
                content = [{"type": "input_text", "text": content}] if content else []
            last["content"] = content + parts
        else:
            items.append({"type": "message", "role": "user", "content": parts})

    @staticmethod
    def _translate_tools(tools: list[ToolSpec]) -> list[dict]:
        return [
            {
                "type": "function",
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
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
        thinking: Optional[dict] = None,
        disable_parallel_tools: bool = True,
        web_search: Optional[bool] = None,
        web_search_domains: Optional[list] = None,
        require_tool: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        input_items = self._translate_messages(messages)
        if images:
            self._attach_images(input_items, images)
        # Effective web-search gate: caller must request it (per-call, e.g. the
        # org+provider gate the planner computes) AND the client must have been
        # constructed web-search-capable. Default (None) = off, so non-planner
        # call sites never trigger it.
        use_web_search = bool(web_search) and self.enable_web_search

        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "input": input_items,
            "stream": True,
        }
        # The Responses path historically sends no temperature (reasoning models
        # reject it); only an explicit admin-configured value is forwarded, and
        # not to reasoning models, which 400 on any sampling parameter.
        if self.temperature is not None and not model_id.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")):
            request_kwargs["temperature"] = self.temperature
        if system:
            if is_gpt62_chat(capability_model(self, model_id)):
                input_items.insert(0, {"role": "developer", "content": system})
            else:
                request_kwargs["instructions"] = system
        request_tools: list[dict] = self._translate_tools(tools) if tools else []
        if use_web_search:
            # Provider-executed server tool. Runs inside the Responses API and
            # streams web_search_call items + url_citation annotations inline.
            # search_context_size="high" makes it search more thoroughly and
            # open more results — measurably better recall on harder pages.
            web_tool: dict[str, Any] = {"type": "web_search", "search_context_size": "high"}
            if web_search_domains:
                # Hard-scope to the user's domains. This makes the tool open/read
                # those pages (open_page action) instead of snippet search.
                web_tool["filters"] = {"allowed_domains": list(web_search_domains)[:20]}
            request_tools.append(web_tool)
        if request_tools:
            request_kwargs["tools"] = request_tools
            if require_tool and not getattr(self, "_rejects_required_tool_choice", False):
                request_kwargs["tool_choice"] = "required"
            # Only constrain parallelism for our function tools; the server-side
            # web_search tool is unaffected.
            # BOW_FORCE_PARALLEL_TOOLS relaxes single-tool mode (mirrors
            # anthropic_client) so concurrent multi-tool dispatch can run.
            if os.environ.get("BOW_FORCE_PARALLEL_TOOLS", "").lower() in ("1", "true", "yes"):
                disable_parallel_tools = False
            if tools and disable_parallel_tools:
                request_kwargs["parallel_tool_calls"] = False
        if client_reasons(self, model_id):
            reasoning = {}
            requested = selected_effort(thinking)
            efforts = efforts_for_client(self, model_id)
            effort = clamp_effort(requested, efforts)
            if requested == "off" and client_mode(self) in ("auto", "like"):
                # Explicit off asks for none, or the least the model allows.
                # An unset configuration retains the provider default.
                effort = off_effort_for_client(self, model_id, efforts)
            if effort != "none" and supports_openai_summary(capability_model(self, model_id)):
                reasoning["summary"] = "auto"
            if effort and client_mode(self) != "custom":
                reasoning["effort"] = effort
            if reasoning:
                request_kwargs["reasoning"] = reasoning
                request_kwargs.pop("temperature", None)
            if requested:
                merge_raw_params(request_kwargs, raw_params_for(self, requested, effort))

        # Track open tool calls: call_id → {name, args_buffer}
        open_calls: dict[str, dict] = {}
        reasoning_active = False
        usage = LLMUsage()
        stop_reason = "end_turn"
        raw_stop_reason: Optional[str] = None
        filter_categories: list[str] = []

        if self._azure_mode:
            if self._azure_responses_api_version is None:
                raise ValueError(
                    f"This gateway's api-version ({self._azure_api_version}) predates the Responses API, "
                    f"which needs {_RESPONSES_MIN_API_VERSION} or later. Tool calls on this model go through "
                    f"Responses: use the gateway's URL for a newer API version as the endpoint."
                )
            request_kwargs["extra_query"] = {"api-version": self._azure_responses_api_version}
        try:
            stream = await self.async_client.responses.create(**request_kwargs)
        except Exception as exc:
            if not rejects_forced_tool_choice(exc, request_kwargs):
                raise
            # Endpoint only takes "auto"/"none" (vLLM + gpt-oss/Harmony): resend
            # with the default choice and stop forcing on this client.
            self._rejects_required_tool_choice = True
            request_kwargs.pop("tool_choice", None)
            stream = await self.async_client.responses.create(**request_kwargs)
        async for event in stream:
            etype = getattr(event, "type", None)

            if etype == "response.output_item.added":
                item = getattr(event, "item", None)
                if item is None:
                    continue
                itype = getattr(item, "type", None)
                if itype == "function_call":
                    # item.id  → key used by subsequent delta/done events (item_id)
                    # item.call_id → the model-assigned call ID we expose externally
                    item_id = getattr(item, "id", "") or ""
                    call_id = getattr(item, "call_id", "") or ""
                    name = getattr(item, "name", "") or ""
                    open_calls[item_id] = {"call_id": call_id, "name": name, "args_buffer": ""}
                    yield ToolUseStartEvent(id=call_id, name=name)
                elif itype == "reasoning":
                    reasoning_active = True
                    yield ReasoningStartEvent()
                elif itype == "web_search_call":
                    # Provider-executed search begins. The query is not populated
                    # yet here — it arrives on the completed item (see done).
                    item_id = getattr(item, "id", "") or ""
                    action = getattr(item, "action", None)
                    query = getattr(action, "query", None) if action else None
                    yield WebSearchStartEvent(id=item_id, query=query)

            elif etype == "response.output_text.annotation.added":
                annotation = getattr(event, "annotation", None)
                # Annotation is a dict-like (url_citation) on Azure/OpenAI.
                if isinstance(annotation, dict):
                    a_type = annotation.get("type")
                    url = annotation.get("url")
                    title = annotation.get("title")
                else:
                    a_type = getattr(annotation, "type", None)
                    url = getattr(annotation, "url", None)
                    title = getattr(annotation, "title", None)
                if a_type == "url_citation" and url:
                    yield WebSearchResultEvent(url=url, title=title)

            elif etype == "response.output_item.done":
                item = getattr(event, "item", None)
                if item is None:
                    continue
                itype = getattr(item, "type", None)
                if itype == "reasoning" and reasoning_active:
                    reasoning_active = False
                    yield ReasoningCompleteEvent(text="")
                elif itype == "web_search_call":
                    # Completed call — populated now. The action is one of
                    # search (query/queries), open_page (url), or find (url).
                    item_id = getattr(item, "id", "") or ""
                    action = getattr(item, "action", None)
                    a_url = getattr(action, "url", None) if action else None
                    query = (getattr(action, "query", None) if action else None) or a_url
                    queries = (getattr(action, "queries", None) if action else None)
                    if not queries and a_url:
                        queries = [a_url]
                    status = getattr(item, "status", None)
                    yield WebSearchCompleteEvent(id=item_id, query=query, queries=queries, status=status)

            elif etype == "response.output_text.delta":
                text = getattr(event, "delta", "") or ""
                if text:
                    yield TextDeltaEvent(text=text)

            elif etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                text = getattr(event, "delta", "") or ""
                if text:
                    yield ReasoningDeltaEvent(text=text)

            elif etype == "response.reasoning_summary_text.done":
                # Reasoning summaries arrive as multiple "summary parts," each a
                # self-contained markdown section starting with a bold header.
                # Insert a paragraph break so consecutive parts don't render as
                # one inline blob (`…task.**Next section**`).
                yield ReasoningDeltaEvent(text="\n\n")

            elif etype == "response.function_call_arguments.delta":
                item_id = getattr(event, "item_id", "") or ""
                delta = getattr(event, "delta", "") or ""
                if delta and item_id in open_calls:
                    open_calls[item_id]["args_buffer"] += delta
                    yield ToolUseInputDeltaEvent(id=open_calls[item_id]["call_id"], partial_json=delta)

            elif etype == "response.function_call_arguments.done":
                item_id = getattr(event, "item_id", "") or ""
                if item_id in open_calls:
                    pending = open_calls.pop(item_id)
                    raw = getattr(event, "arguments", "") or pending["args_buffer"]
                    parsed = parse_tool_call_arguments(raw, pending["name"])
                    stop_reason = "tool_use"
                    yield ToolUseCompleteEvent(id=pending["call_id"], name=pending["name"], input=parsed)

            # A stream ends with response.completed, or with response.incomplete
            # when it was cut short. Azure OpenAI ends a prompt its content
            # filter blocked (e.g. Prompt Shields' jailbreak detector) with
            # HTTP 200, a canned "I'm sorry, but I cannot assist with that
            # request." text delta, then response.incomplete carrying
            # incomplete_details.reason == "content_filter". Reading only
            # response.completed turned that into a successful answer.
            elif etype in ("response.completed", "response.incomplete"):
                response = getattr(event, "response", None)
                usage = OpenAi._extract_usage(getattr(response, "usage", None))
                status = getattr(response, "status", None) if response else None
                if status == "incomplete" or etype == "response.incomplete":
                    details = getattr(response, "incomplete_details", None) if response else None
                    reason = details.get("reason") if isinstance(details, dict) else getattr(details, "reason", None)
                    raw_stop_reason = reason or "incomplete"
                    stop_reason = "other" if reason == "content_filter" else "max_tokens"
                    if reason == "content_filter":
                        filter_categories = _filtered_categories(
                            getattr(response, "content_filters", None) if response else None
                        )

        yield MessageStopEvent(stop_reason=stop_reason, raw_stop_reason=raw_stop_reason,
                               content_filter_categories=filter_categories)
        yield UsageEvent(
            input_tokens=usage.prompt_tokens,
            output_tokens=usage.completion_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_creation_tokens=usage.cache_creation_tokens,
            cache_write_12h_tokens=usage.cache_write_12h_tokens,
            reasoning_tokens=usage.reasoning_tokens,
        )
        self._set_last_usage(usage)
