
from app.ai.llm.clients.chat_effort import apply_chat_reasoning, create_chat_stream
from app.ai.llm.toolcall_args import parse_tool_call_arguments
import os
from openai import AzureOpenAI, AsyncAzureOpenAI
from app.ai.llm.header_injection import IdentityHeaders, httpx_identity_hooks
from typing import AsyncGenerator, AsyncIterator, Any, Optional

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import (
    ImageInput,
    LLMResponse,
    LLMStreamEvent,
    LLMUsage,
    Message,
    MessageStopEvent,
    ReasoningStartEvent,
    ReasoningDeltaEvent,
    ReasoningCompleteEvent,
    TextDeltaEvent,
    ToolSpec,
    ToolUseCompleteEvent,
    ToolUseInputDeltaEvent,
    ToolUseStartEvent,
    UsageEvent,
)


# Pinned GA version for the deployment-scoped route. Not admin-configurable:
# it was, briefly, and never had a demonstrable case — the v1 surfaces take no
# api-version at all, and this default has served the deployment route unchanged
# since 2024. Bump it here when a newer GA adds something the client needs.
_API_VERSION = "2024-10-21"
# Public name for callers outside this module (the gateway route's fallback).
DEFAULT_API_VERSION = _API_VERSION


class AzureClient(LLMClient):
    # Class-level default so instances created without __init__ (test doubles
    # built via __new__) still resolve the attribute.
    temperature: float | None = None

    def __init__(self, api_key: str | None, endpoint_url: str | None = None, temperature: float | None = None,
                 default_headers: dict | None = None,
                 azure_ad_token_provider=None,
                 identity_headers: IdentityHeaders | None = None,
                 base_url: str | None = None,
                 api_version: str | None = None):
        super().__init__()
        # Admin-configured override; None keeps the per-call historical default
        # (see _default_temperature).
        self.temperature = temperature
        # endpoint_url must be an Azure OpenAI resource root, e.g.
        # https://<resource>.openai.azure.com — this client speaks the
        # deployment-scoped route (/openai/deployments/{name}/...?api-version=)
        # that only that surface serves. Azure AI Foundry endpoints are routed
        # to the OpenAI-compatible client instead (see the azure branch of LLM.__init__).
        #
        # base_url instead: an API gateway that republishes the resource's
        # dated API under a path of its own (see app.ai.llm.llm._azure_gateway)
        # — the SDK appends /deployments/{name}/... to it as it would to
        # <resource>/openai, and api_version is what the gateway's URL carries.
        if base_url is not None:
            from app.ai.llm.clients.openai_client import split_base_url_query

            base_url, default_query = split_base_url_query(base_url)
            client_kwargs: dict = {"base_url": base_url, "api_version": api_version or _API_VERSION}
            if default_query:
                client_kwargs["default_query"] = default_query
        else:
            client_kwargs = {
                "azure_endpoint": endpoint_url,
                "api_version": _API_VERSION,
            }
        # Entra ID auth: an azure-identity bearer-token provider replaces the
        # static API key (the SDK requires exactly one of the two).
        if azure_ad_token_provider is not None:
            client_kwargs["azure_ad_token_provider"] = azure_ad_token_provider
        else:
            client_kwargs["api_key"] = api_key
        if default_headers:
            client_kwargs["default_headers"] = default_headers
        # endpoint_url is admin-configured: validate and pin every request to
        # the checked address (app.core.egress), as for custom base_urls.
        # Identity-forwarding headers resolve per request via an httpx hook.
        from app.ai.llm.clients.openai_client import pinned_openai_http_clients

        sync_hooks = httpx_identity_hooks(identity_headers, is_async=False)
        async_hooks = httpx_identity_hooks(identity_headers, is_async=True)
        sync_http, async_http = pinned_openai_http_clients({}, sync_hooks, async_hooks)
        self.client = AzureOpenAI(**client_kwargs, http_client=sync_http)
        self.async_client = AsyncAzureOpenAI(**client_kwargs, http_client=async_http)

    def _resolve_temperature(self, model_id: str) -> float:
        """Admin-configured value when set, else the historical default
        (gpt-5 deployments only accept their default of 1)."""
        if self.temperature is not None:
            return self.temperature
        return 1.0 if "gpt-5" in model_id else 0.3

    # Same wire format as the OpenAI chat client: one implementation, in OpenAi.
    _build_content = staticmethod(OpenAi._build_content)

    def inference(self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None,
                  system: Optional[str] = None, thinking: Optional[dict] = None) -> LLMResponse:
        """``system`` is the run-invariant half of the prompt; see LLMClient.inference.

        OpenAI-family caching is automatic on a prefix of >= 1024 tokens, and a
        system message renders at position 0, so splitting the stable half out
        is what makes a one-shot call cacheable here too — no marker to attach.
        """
        # For Azure, model_id is the deployment (deployment name)
        temperature = self._resolve_temperature(model_id)

        _msgs = [{"role": "user", "content": self._build_content(prompt, images)}]
        if system:
            _msgs = [{"role": "system", "content": system}] + _msgs
        params = {"messages": _msgs, "model": model_id, "temperature": temperature}
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        chat_completion = self.client.chat.completions.create(**params)
        usage = self._extract_usage(getattr(chat_completion, "usage", None))
        self._set_last_usage(usage)
        content = chat_completion.choices[0].message.content or ""
        return LLMResponse(text=content, usage=usage)

    async def inference_stream(
        self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None, *, max_output_tokens: Optional[int] = None, thinking: Optional[dict] = None
    ) -> AsyncGenerator[str, None]:
        # For Azure, model_id is the deployment (deployment name)
        temperature = self._resolve_temperature(model_id)

        client = self.async_client.with_options(max_retries=0) if max_output_tokens is not None else self.async_client
        params = {"model": model_id, "messages": [{"role": "user", "content": self._build_content(prompt, images)}],
                  "temperature": temperature, "stream": True}
        if max_output_tokens is not None:
            params["max_completion_tokens"] = max_output_tokens
        if thinking is not None:
            apply_chat_reasoning(self, model_id, params, thinking)
        stream = await client.chat.completions.create(**params)

        prompt_tokens = 0
        completion_tokens = 0
        try:
            async for chunk in stream:
                if not chunk.choices:
                    # heartbeat/control packets; may still carry usage
                    usage = self._extract_usage(getattr(chunk, "usage", None))
                    if usage.prompt_tokens or usage.completion_tokens:
                        prompt_tokens = usage.prompt_tokens or prompt_tokens
                        completion_tokens = usage.completion_tokens or completion_tokens
                    continue

                if max_output_tokens is not None and getattr(chunk.choices[0], "finish_reason", None) == "length":
                    raise ValueError("Model output limit reached")
                delta = chunk.choices[0].delta
                if delta and delta.content:
                    yield delta.content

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

    # Same wire format as the OpenAI chat client: one implementation, in OpenAi.
    _translate_messages = staticmethod(OpenAi._translate_messages)

    @staticmethod
    def _translate_tools(tools: list[ToolSpec]) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in tools
        ]

    # Same wire format as the OpenAI chat client: one implementation, in OpenAi.
    _attach_images = staticmethod(OpenAi._attach_images)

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

        temperature = self._resolve_temperature(model_id)
        request_kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": oai_messages,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request_kwargs["tools"] = self._translate_tools(tools)
            request_kwargs["tool_choice"] = "required" if require_tool else "auto"
            # BOW_FORCE_PARALLEL_TOOLS relaxes single-tool mode (mirrors
            # anthropic_client) so concurrent multi-tool dispatch can run.
            if os.environ.get("BOW_FORCE_PARALLEL_TOOLS", "").lower() in ("1", "true", "yes"):
                disable_parallel_tools = False
            if disable_parallel_tools:
                request_kwargs["parallel_tool_calls"] = False
        efforts = apply_chat_reasoning(self, model_id, request_kwargs, thinking)
        reasoning_text = ""
        reasoning_active = False

        open_calls: dict[int, dict] = {}
        reasoning_tokens = 0
        prompt_tokens = 0
        completion_tokens = 0
        cache_read_tokens = 0
        stop_reason: str | None = None

        stream = await create_chat_stream(self.async_client, request_kwargs, efforts)
        async for chunk in stream:
            usage = self._extract_usage(getattr(chunk, "usage", None))
            if usage.reasoning_tokens:
                reasoning_tokens = usage.reasoning_tokens
            if usage.prompt_tokens:
                prompt_tokens = usage.prompt_tokens
            if usage.completion_tokens:
                completion_tokens = usage.completion_tokens
            if usage.cache_read_tokens:
                cache_read_tokens = usage.cache_read_tokens

            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            if choice.finish_reason:
                stop_reason = choice.finish_reason

            # Azure can emit chunks with a non-empty `choices` array but a
            # `None` delta (e.g. content-filter / annotation-only packets).
            # Guard before touching attributes to avoid
            # "'NoneType' object has no attribute 'content'".
            if delta is None:
                continue
            # Compatible servers use either of these fields. Only emit text
            # actually supplied by the provider; never synthesize reasoning.
            reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            if isinstance(reasoning, str) and reasoning:
                if not reasoning_active:
                    yield ReasoningStartEvent()
                    reasoning_active = True
                reasoning_text += reasoning
                yield ReasoningDeltaEvent(text=reasoning)
            if reasoning_active and (delta.content or delta.tool_calls):
                yield ReasoningCompleteEvent(text=reasoning_text)
                reasoning_active = False
                reasoning_text = ""

            if delta.content:
                yield TextDeltaEvent(text=delta.content)

            if delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    idx = tc_delta.index
                    if idx not in open_calls:
                        open_calls[idx] = {
                            "id": tc_delta.id or "",
                            "name": getattr(tc_delta.function, "name", "") or "",
                            "args_buffer": "",
                        }
                        yield ToolUseStartEvent(
                            id=open_calls[idx]["id"],
                            name=open_calls[idx]["name"],
                        )
                    else:
                        if tc_delta.id:
                            open_calls[idx]["id"] = tc_delta.id
                        if getattr(tc_delta.function, "name", None):
                            open_calls[idx]["name"] = tc_delta.function.name

                    fragment = getattr(tc_delta.function, "arguments", "") or ""
                    if fragment:
                        open_calls[idx]["args_buffer"] += fragment
                        yield ToolUseInputDeltaEvent(
                            id=open_calls[idx]["id"],
                            partial_json=fragment,
                        )

        for pending in open_calls.values():
            raw = pending["args_buffer"]
            parsed = parse_tool_call_arguments(raw, pending["name"])
            yield ToolUseCompleteEvent(
                id=pending["id"],
                name=pending["name"],
                input=parsed,
            )

        _stop_map = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}
        if reasoning_active:
            yield ReasoningCompleteEvent(text=reasoning_text)
        yield MessageStopEvent(
            stop_reason=_stop_map.get(stop_reason or "", "other"),
            raw_stop_reason=stop_reason,
        )

        yield UsageEvent(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        self._set_last_usage(LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_read_tokens=cache_read_tokens,
            reasoning_tokens=reasoning_tokens,
        ))

    def test_connection(self):
        return True

    @staticmethod
    def _extract_usage(raw: Any) -> LLMUsage:
        if raw is None:
            return LLMUsage()
        # Azure OpenAI runs on the same backend as OpenAI; prompt caching is
        # automatic on prefixes >= 1024 tokens, exposed via
        # prompt_tokens_details.cached_tokens. 50% input discount on hit.
        if isinstance(raw, dict):
            prompt = raw.get("prompt_tokens") or 0
            completion = raw.get("completion_tokens") or 0
            details = raw.get("prompt_tokens_details") or {}
            cache_read = (details.get("cached_tokens") if isinstance(details, dict) else 0) or 0
            # Reasoning tokens ride inside completion_tokens and bill at the
            # output rate; tracked separately so thinking spend is attributable.
            out_details = raw.get("completion_tokens_details") or {}
            reasoning = (out_details.get("reasoning_tokens") if isinstance(out_details, dict) else 0) or 0
            return LLMUsage(
                prompt_tokens=int(prompt or 0),
                completion_tokens=int(completion or 0),
                cache_read_tokens=int(cache_read or 0),
                reasoning_tokens=int(reasoning or 0),
            )
        prompt = getattr(raw, "prompt_tokens", 0) or getattr(raw, "prompt_tokens_cost", 0) or 0
        completion = getattr(raw, "completion_tokens", 0) or getattr(raw, "completion_tokens_cost", 0) or 0
        details = getattr(raw, "prompt_tokens_details", None)
        cache_read = getattr(details, "cached_tokens", 0) if details is not None else 0
        out_details = getattr(raw, "completion_tokens_details", None)
        reasoning = getattr(out_details, "reasoning_tokens", 0) if out_details is not None else 0
        return LLMUsage(
            prompt_tokens=int(prompt or 0),
            completion_tokens=int(completion or 0),
            cache_read_tokens=int(cache_read or 0),
            reasoning_tokens=int(reasoning or 0),
        )
