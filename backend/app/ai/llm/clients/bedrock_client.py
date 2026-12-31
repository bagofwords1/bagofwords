import asyncio
import threading
import base64
import json

from app.ai.llm.header_injection import IdentityHeaders
from app.ai.llm.toolcall_args import parse_tool_call_arguments
import os
import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import AsyncGenerator, AsyncIterator, Optional

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from app.ai.llm.clients.base import LLMClient
from app.core.aws_session import cached_aws_session
from app.ai.llm.reasoning import (
    claude_off_params, _effort_to_thinking_config, capability_model as _capability_model, clamp_effort,
    client_mode, deep_effort_max_tokens, efforts_for_client, merge_raw_params, raw_params_for, selected_effort,
)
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

_STREAM_EXECUTOR = ThreadPoolExecutor(max_workers=4)

# RoleSessionName when the admin sets none; shows in the role's CloudTrail.
DEFAULT_ROLE_SESSION_NAME = "bow-llm"


def _int_env(name: str, default: int) -> int:
    """Read a positive int from the environment, falling back on any bad value."""
    try:
        val = int(os.environ.get(name, "").strip())
        return val if val > 0 else default
    except (TypeError, ValueError):
        return default


# Bedrock streaming responses can have long inter-event gaps — large
# long-context prompts mean a long time-to-first-token and pauses between
# chunks — which blow past botocore's default 60s read timeout and surface as
# "AWSHTTPSConnectionPool(...): Read timed out" mid-stream. Give each socket
# read a generous window while keeping connect fast, so a genuinely
# unreachable endpoint still fails quickly instead of hanging. Both are
# env-overridable so prod can tune without a redeploy.
_READ_TIMEOUT_S = _int_env("BEDROCK_READ_TIMEOUT_S", 300)
_CONNECT_TIMEOUT_S = _int_env("BEDROCK_CONNECT_TIMEOUT_S", 10)


def _http_config(**overrides) -> Config:
    """botocore Config with Bedrock-appropriate socket timeouts.

    ``read_timeout`` is the per-read gap (not a total-response budget), so a
    high value tolerates slow streams without capping overall latency. Extra
    kwargs (e.g. ``signature_version``) merge in for the caller's auth mode.
    """
    return Config(
        read_timeout=_READ_TIMEOUT_S,
        connect_timeout=_CONNECT_TIMEOUT_S,
        # One session (connection pool) serves every Bedrock client in the
        # process (_share_http_session), so allow concurrent runs to keep
        # their connections instead of discarding them.
        max_pool_connections=50,
        **overrides,
    )


_shared_http_session = None
_shared_http_session_lock = threading.Lock()


def _share_http_session(client) -> None:
    """Point ``client`` at the process-wide botocore HTTP session.

    A boto3 client is built per message; each brought its own urllib3 pool,
    so every message opened a new TLS connection to Bedrock. The session is
    only the connection pool: signing, the Bearer key and custom headers are
    per-client event hooks and stay with each client. Thread-safe (urllib3).
    """
    global _shared_http_session
    try:
        endpoint = client._endpoint
    except AttributeError:
        return
    with _shared_http_session_lock:
        if _shared_http_session is None:
            _shared_http_session = endpoint.http_session
            return
        own, endpoint.http_session = endpoint.http_session, _shared_http_session
    try:
        own.close()
    except Exception:
        pass


# Map MIME types to Bedrock image format strings
_MIME_TO_FORMAT = {
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/gif": "gif",
    "image/webp": "webp",
}


# Output limit for streaming calls. Always sent: without one, Bedrock stops some
# models very early (measured live: Nova Pro at 2,000 tokens, Nova 2 Lite at
# 1,000), although the API reference says the default is the model's maximum.
_STREAM_MAX_TOKENS = 32768
# Accepted by every Bedrock text model tried. Used when a model refuses the
# limit above, and for one-shot calls: those return nothing until the whole
# reply is done, so a long one could outlive the socket read timeout.
_SAFE_MAX_TOKENS = 8192
# Models that refused _STREAM_MAX_TOKENS, so later calls skip the failed try.
_SMALL_OUTPUT_MODELS: set[str] = set()


def _bedrock_max_tokens() -> Optional[int]:
    """Admin's output-token limit (BOW_BEDROCK_MAX_TOKENS), None when unset or invalid."""
    try:
        value = int(os.environ.get("BOW_BEDROCK_MAX_TOKENS", "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


# Bedrock's Converse API caches at explicit `cachePoint` blocks inserted into
# the system, tools and messages sections — there is no cache_control here, so a
# client that never inserts one silently pays full price on every turn even
# though the platform has supported Claude prompt caching for some time.
#
# Two guards, both of which are hard failures rather than lost savings:
#
#   * Explicit cache points are rejected on model families that do not support
#     them (the OpenAI-family models Bedrock also serves), so this is gated on
#     an allowlist of families known to accept them rather than applied blindly.
#   * "Cache point cannot be inserted after reasoning block" is a
#     ValidationException, so a cache point never follows a reasoning block.
#
# BOW_BEDROCK_PROMPT_CACHE=0 disables the whole mechanism without a deploy.
_BEDROCK_CACHE_FAMILIES = ("anthropic.", "claude", "amazon.nova", "nova-")

_CACHE_POINT = {"cachePoint": {"type": "default"}}


def _bedrock_cache_enabled(model_id: str) -> bool:
    import os
    if (os.environ.get("BOW_BEDROCK_PROMPT_CACHE") or "").strip().lower() in ("0", "false", "no", "off"):
        return False
    name = (model_id or "").strip().lower()
    return any(tag in name for tag in _BEDROCK_CACHE_FAMILIES)


def _ends_with_reasoning(blocks: list) -> bool:
    """Whether the last content block is a reasoning block.

    Bedrock rejects a cache point placed directly after one, so the caller
    skips the marker rather than risking a non-retryable ValidationException.
    """
    if not blocks:
        return False
    last = blocks[-1]
    return isinstance(last, dict) and (
        "reasoningContent" in last or "reasoning_content" in last
    )


class BedrockClient(LLMClient):
    """
    AWS Bedrock client using the native Converse API (boto3).

    Auth modes:
      - iam: uses the standard AWS credential chain (IRSA, env vars, instance role, etc.)
      - access_keys: uses explicit AWS access key ID and secret access key
      - api_key: uses a Bedrock API key as a per-client Bearer token

    iam and access_keys can also assume an IAM role (``role_arn``): calls are
    then signed as that role, with credentials refreshed before they expire.
    access_keys accepts a session token for temporary (``ASIA...``) keys.

    Supports application inference profiles — pass the profile ARN as model_id.
    """

    _SUPPORTED_AUTH_MODES = {"iam", "access_keys", "api_key"}

    def __init__(
        self,
        region: str,
        auth_mode: str = "iam",
        api_key: Optional[str] = None,
        aws_access_key_id: Optional[str] = None,
        aws_secret_access_key: Optional[str] = None,
        aws_session_token: Optional[str] = None,
        role_arn: Optional[str] = None,
        external_id: Optional[str] = None,
        role_session_name: Optional[str] = None,
        extra_headers: Optional[dict] = None,
        identity_headers: Optional[IdentityHeaders] = None,
    ):
        super().__init__()
        if auth_mode not in self._SUPPORTED_AUTH_MODES:
            raise ValueError(
                f"Unsupported auth_mode '{auth_mode}'. "
                f"Supported modes: {', '.join(sorted(self._SUPPORTED_AUTH_MODES))}."
            )

        if auth_mode == "api_key":
            if not api_key:
                raise ValueError("Bedrock auth_mode 'api_key' requires an api_key.")
            # boto3 has no per-client parameter for Bedrock API keys, and the
            # AWS_BEARER_TOKEN_BEDROCK env var is process-global — unsafe when
            # multiple orgs' providers share one process. Skip SigV4 signing
            # and inject the key as a Bearer token on this client's requests only.
            self.client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=_http_config(signature_version=UNSIGNED),
            )
            def _add_bearer_auth(request, **kwargs):
                request.headers["Authorization"] = f"Bearer {api_key}"

            self.client.meta.events.register(
                "request-created.bedrock-runtime.*", _add_bearer_auth
            )
        elif auth_mode == "access_keys":
            if not aws_access_key_id or not aws_secret_access_key:
                raise ValueError(
                    "Bedrock auth_mode 'access_keys' requires both "
                    "aws_access_key_id and aws_secret_access_key."
                )
            session = cached_aws_session(
                region=region,
                access_key_id=aws_access_key_id,
                secret_access_key=aws_secret_access_key,
                session_token=aws_session_token or None,
                role_arn=role_arn or None,
                external_id=external_id or None,
                role_session_name=role_session_name or DEFAULT_ROLE_SESSION_NAME,
            )
            self.client = session.client("bedrock-runtime", config=_http_config())
        elif role_arn:
            session = cached_aws_session(
                region=region,
                role_arn=role_arn,
                external_id=external_id or None,
                role_session_name=role_session_name or DEFAULT_ROLE_SESSION_NAME,
            )
            self.client = session.client("bedrock-runtime", config=_http_config())
        else:
            self.client = boto3.client(
                "bedrock-runtime", region_name=region, config=_http_config()
            )

        if extra_headers or identity_headers is not None:
            # Same request-created hook the api_key Bearer injection uses. It
            # fires after SigV4 signing, and the signature only covers signed
            # headers, so appending unsigned custom headers here is safe for
            # every auth mode. Identity headers resolve here, per request, so
            # a value that changes mid-run reaches every call.
            _headers = dict(extra_headers or {})

            def _add_extra_headers(request, **kwargs):
                for name, value in _headers.items():
                    request.headers[name] = value
                if identity_headers is not None:
                    for name, value in identity_headers().items():
                        request.headers[name] = value

            self.client.meta.events.register(
                "request-created.bedrock-runtime.*", _add_extra_headers
            )

        _share_http_session(self.client)
        self._region = region
        self._auth_mode = auth_mode

    @staticmethod
    def _image_block(img: ImageInput) -> Optional[dict]:
        """Translate an ImageInput into a Bedrock Converse image content block.

        Returns None for URL sources — the Converse API only accepts image
        bytes (or S3 refs), not URLs, so a URL image is skipped rather than
        sent in a form Bedrock would reject.

        Converse also rejects the ENTIRE request (ValidationException 400) if
        any single image exceeds its per-image byte cap, so an oversized image
        is shrunk here as a last line of defense — sources normalize at
        creation, but one stray big image must degrade, not kill the turn.
        """
        if img.source_type == "url":
            return None
        img = normalize_image_input(img)
        fmt = _MIME_TO_FORMAT.get(img.media_type, "png")
        image_bytes = base64.b64decode(img.data)
        return {
            "image": {
                "format": fmt,
                "source": {"bytes": image_bytes},
            }
        }

    @classmethod
    def _build_content(cls, prompt: str, images: Optional[list[ImageInput]] = None) -> list[dict]:
        """Build Bedrock message content blocks."""
        content: list[dict] = []

        if images:
            for img in images:
                block = cls._image_block(img)
                if block is not None:
                    content.append(block)

        content.append({"text": prompt.strip()})
        return content

    def _apply_reasoning(self, model_id, request_kwargs, thinking):
        mode = client_mode(self)
        if mode == "off":
            thinking = None
        if thinking:
            requested = selected_effort(thinking)
            effort = clamp_effort(requested, efforts_for_client(self, model_id)) or requested
            fields: dict = {}
            if requested == "off" and mode != "custom":
                fields = claude_off_params(_capability_model(self, model_id))
            elif mode != "custom":
                # Claude 4.6+ on Bedrock takes adaptive thinking with the effort
                # in output_config BESIDE thinking (inside it is a
                # ValidationException); Sonnet 5 / Opus 4.7+ reject
                # type=enabled outright. Older Claude keeps a token budget.
                mapped = _effort_to_thinking_config(effort, _capability_model(self, model_id)) if effort else None
                if mapped and mapped.get("type") == "adaptive":
                    fields = {
                        "thinking": {"type": "adaptive", "display": "summarized"},
                        "output_config": {"effort": effort},
                    }
                else:
                    budget = int((mapped or thinking).get("budget_tokens") or 5000)
                    fields = {"thinking": {"type": "enabled", "budget_tokens": budget}}
            merge_raw_params(fields, raw_params_for(self, requested, effort), passthrough_key=None)
            if fields:
                request_kwargs["additionalModelRequestFields"] = fields
            # maxTokens must exceed the thinking budget or the request fails.
            budget = int((fields.get("thinking") or {}).get("budget_tokens") or 0)
            if budget and request_kwargs["inferenceConfig"]["maxTokens"] <= budget:
                request_kwargs["inferenceConfig"]["maxTokens"] = budget + 4096

    def inference(self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None,
                  system: Optional[str] = None, thinking: Optional[dict] = None) -> LLMResponse:
        """``system`` is the run-invariant half; see LLMClient.inference.

        On a cache-capable model family it also carries a Converse cache point,
        which is the only thing that makes a one-shot call cacheable here.
        """
        _kwargs: dict = {
            "modelId": model_id,
            "messages": [{"role": "user", "content": self._build_content(prompt, images)}],
            "inferenceConfig": {"maxTokens": _bedrock_max_tokens() or _SAFE_MAX_TOKENS},
        }
        if system:
            _kwargs["system"] = [{"text": system}]
            if _bedrock_cache_enabled(model_id):
                _kwargs["system"].append(_CACHE_POINT)
        self._apply_reasoning(model_id, _kwargs, thinking)
        response = self.client.converse(**_kwargs)

        # Extract text from response
        output_message = response["output"]["message"]
        text = ""
        for block in output_message.get("content", []):
            if "text" in block:
                text += block["text"]

        # Extract usage
        usage_data = response.get("usage", {})
        usage = LLMUsage(
            prompt_tokens=usage_data.get("inputTokens", 0),
            completion_tokens=usage_data.get("outputTokens", 0),
            # Converse reports cache hits/writes under its own names; without
            # reading them the savings are invisible in llm_usage_records and
            # every cached token prices as if it had never been cached.
            cache_read_tokens=int(usage_data.get("cacheReadInputTokens", 0) or 0),
            cache_creation_tokens=int(usage_data.get("cacheWriteInputTokens", 0) or 0),
            cache_write_5m_tokens=int(usage_data.get("cacheWriteInputTokens", 0) or 0),
        )
        self._set_last_usage(usage)
        return LLMResponse(text=text, usage=usage)

    async def inference_stream(
        self, model_id: str, prompt: str, images: Optional[list[ImageInput]] = None
    ) -> AsyncGenerator[str, None]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        usage_holder: dict = {"inputTokens": 0, "outputTokens": 0,
                              "cacheReadInputTokens": 0, "cacheWriteInputTokens": 0}

        def _sync_stream():
            """Run the blocking boto3 stream in a worker thread."""
            try:
                response = self.client.converse_stream(
                    modelId=model_id,
                    messages=[{"role": "user", "content": self._build_content(prompt, images)}],
                )
                for event in response["stream"]:
                    if "contentBlockDelta" in event:
                        delta = event["contentBlockDelta"].get("delta", {})
                        text = delta.get("text")
                        if text:
                            loop.call_soon_threadsafe(queue.put_nowait, text)

                    if "metadata" in event:
                        usage = event["metadata"].get("usage", {})
                        usage_holder["inputTokens"] = usage.get("inputTokens", usage_holder["inputTokens"])
                        usage_holder["outputTokens"] = usage.get("outputTokens", usage_holder["outputTokens"])
                        usage_holder["cacheReadInputTokens"] = usage.get(
                            "cacheReadInputTokens", usage_holder["cacheReadInputTokens"])
                        usage_holder["cacheWriteInputTokens"] = usage.get(
                            "cacheWriteInputTokens", usage_holder["cacheWriteInputTokens"])
            finally:
                # Always signal end of stream so the async generator unblocks
                loop.call_soon_threadsafe(queue.put_nowait, None)

        # The executor thread doesn't inherit contextvars; carry them so the
        # per-request identity headers see this run's identity.
        future = loop.run_in_executor(_STREAM_EXECUTOR, contextvars.copy_context().run, _sync_stream)

        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk

        # Ensure the thread has finished and propagate any exceptions
        await future

        self._set_last_usage(
            LLMUsage(
                prompt_tokens=usage_holder["inputTokens"],
                completion_tokens=usage_holder["outputTokens"],
                cache_read_tokens=int(usage_holder["cacheReadInputTokens"] or 0),
                cache_creation_tokens=int(usage_holder["cacheWriteInputTokens"] or 0),
                cache_write_5m_tokens=int(usage_holder["cacheWriteInputTokens"] or 0),
            )
        )

    @classmethod
    def _source_image_block(cls, block: dict) -> dict | None:
        """A transcript ``{"type": "image", "source": {...}}`` block as a
        Converse image block; None when it cannot be sent (URL source)."""
        src = block.get("source") or {}
        if src.get("type") == "url" or not src.get("data"):
            return None
        return cls._image_block(ImageInput(
            data=src["data"],
            media_type=src.get("media_type") or "image/png",
            source_type="base64",
        ))

    @classmethod
    def _translate_messages(cls, messages: list[Message]) -> list[dict]:
        out: list[dict] = []
        for msg in messages:
            role = "assistant" if msg.role == "assistant" else "user"
            if isinstance(msg.content, str):
                out.append({"role": role, "content": [{"text": msg.content}]})
                continue

            blocks = msg.content
            text_blocks = [b for b in blocks if b.get("type") == "text"]
            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            tool_results = [b for b in blocks if b.get("type") == "tool_result"]
            # Tool images ride the transcript as image blocks hoisted into the
            # tool-result turn (they are not on the side channel then), so
            # dropping them here meant the model never saw a read_file page.
            image_blocks = [
                ib for ib in (cls._source_image_block(b) for b in blocks if b.get("type") == "image")
                if ib is not None
            ]
            text = " ".join(b.get("text", "") for b in text_blocks if b.get("text"))

            if tool_results:
                content = []
                for tr in tool_results:
                    tr_content = tr.get("content", "")
                    if not isinstance(tr_content, str):
                        tr_content = json.dumps(tr_content, default=str)
                    content.append({
                        "toolResult": {
                            "toolUseId": tr["tool_use_id"],
                            "content": [{"text": tr_content}],
                        }
                    })
                # toolResult blocks lead the turn (Anthropic models reject any
                # block before them); images, then the turn's own text
                # (clock, steering, nudges) follow.
                content.extend(image_blocks)
                if text.strip():
                    content.append({"text": text})
                out.append({"role": "user", "content": content})
            elif tool_uses:
                content = []
                for tc in tool_uses:
                    content.append({
                        "toolUse": {
                            "toolUseId": tc["id"],
                            "name": tc["name"],
                            "input": tc.get("input", {}),
                        }
                    })
                if text_blocks:
                    content.insert(0, {"text": " ".join(b.get("text", "") for b in text_blocks)})
                out.append({"role": "assistant", "content": content})
            else:
                content = list(image_blocks)
                if text.strip() or not content:
                    content.append({"text": text})
                out.append({"role": role, "content": content})
        return out

    @staticmethod
    def _translate_tools(tools: list[ToolSpec]) -> dict:
        return {
            "tools": [
                {
                    "toolSpec": {
                        "name": t.name,
                        "description": t.description,
                        "inputSchema": {"json": t.input_schema},
                    }
                }
                for t in tools
            ]
        }

    async def inference_stream_v2(
        self,
        model_id: str,
        messages: list[Message],
        system: Optional[str] = None,
        tools: Optional[list[ToolSpec]] = None,
        images: Optional[list[ImageInput]] = None,
        thinking: Optional[dict] = None,
        disable_parallel_tools: bool = True,
    ) -> AsyncIterator[LLMStreamEvent]:
        loop = asyncio.get_running_loop()
        event_queue: asyncio.Queue = asyncio.Queue()

        bedrock_messages = self._translate_messages(messages)
        # Attach any images to the last user message as Converse image blocks.
        # Without this, the `images` argument is silently dropped and a
        # vision-capable Bedrock model receives no image at all — it then
        # hallucinates that it "cannot see" the attachment. Mirrors the
        # Anthropic client, which folds images into the last user turn.
        if images:
            image_blocks = [b for b in (self._image_block(img) for img in images) if b is not None]
            if image_blocks:
                if bedrock_messages and bedrock_messages[-1]["role"] == "user":
                    # toolResult blocks must stay first in the user turn that
                    # answers a tool_use — Anthropic models reject the request
                    # ("tool_use ids were found without tool_result blocks
                    # immediately after") when any other block precedes them.
                    # Images land after the tool results but ahead of plain
                    # text (Anthropic recommends images before text).
                    last = bedrock_messages[-1]
                    results = [b for b in last["content"] if "toolResult" in b]
                    rest = [b for b in last["content"] if "toolResult" not in b]
                    last["content"] = results + image_blocks + rest
                else:
                    bedrock_messages.append({"role": "user", "content": image_blocks})
        request_kwargs: dict = {
            "modelId": model_id,
            "messages": bedrock_messages,
        }
        admin_limit = _bedrock_max_tokens()
        # Thinking, text and tool arguments share the limit, so the deepest
        # efforts get more room, as on the direct Anthropic client.
        limit = admin_limit or deep_effort_max_tokens(
            selected_effort(thinking), getattr(self, "max_output_tokens", None)
        ) or _STREAM_MAX_TOKENS
        if admin_limit is None and model_id in _SMALL_OUTPUT_MODELS:
            limit = _SAFE_MAX_TOKENS
        request_kwargs["inferenceConfig"] = {"maxTokens": limit}
        _cache_on = _bedrock_cache_enabled(model_id)
        if system:
            request_kwargs["system"] = [{"text": system}]
            if _cache_on:
                # The system prompt is the most stable block in the request.
                request_kwargs["system"].append(_CACHE_POINT)
        self._apply_reasoning(model_id, request_kwargs, thinking)
        if tools:
            tc = self._translate_tools(tools)
            # disableParallelToolUse in toolChoice.auto requires botocore ≥ 1.37;
            # skip it to keep compatibility with older botocore versions.
            if _cache_on and isinstance(tc, dict) and isinstance(tc.get("tools"), list) and tc["tools"]:
                # The tool catalog is usually the single largest block in the
                # request and is byte-stable for the whole run.
                tc = {**tc, "tools": list(tc["tools"]) + [_CACHE_POINT]}
            request_kwargs["toolConfig"] = tc

        if _cache_on and bedrock_messages:
            # Everything up to and including the last settled turn is stable for
            # the rest of the run; the newest turn is not, so the marker goes on
            # the second-to-last message when there is one.
            _target = bedrock_messages[-2] if len(bedrock_messages) > 2 else None
            if _target is not None and isinstance(_target.get("content"), list):
                if not _ends_with_reasoning(_target["content"]):
                    _target["content"] = list(_target["content"]) + [_CACHE_POINT]

        def _sync_stream():
            try:
                try:
                    response = self.client.converse_stream(**request_kwargs)
                except ClientError as exc:
                    # Our own limit can be above what this model (or what is
                    # left of its context window) allows. Bedrock says so
                    # before generating anything; try once with the safe one.
                    # An admin's limit is never changed.
                    if (
                        admin_limit is not None
                        or limit <= _SAFE_MAX_TOKENS
                        or exc.response["Error"].get("Code") != "ValidationException"
                        or "token" not in str(exc).lower()
                    ):
                        raise
                    request_kwargs["inferenceConfig"] = {"maxTokens": _SAFE_MAX_TOKENS}
                    self._apply_reasoning(model_id, request_kwargs, thinking)
                    response = self.client.converse_stream(**request_kwargs)
                    if "exceeds the model limit" in str(exc):
                        _SMALL_OUTPUT_MODELS.add(model_id)
                for event in response["stream"]:
                    loop.call_soon_threadsafe(event_queue.put_nowait, event)
            finally:
                loop.call_soon_threadsafe(event_queue.put_nowait, None)

        # The executor thread doesn't inherit contextvars; carry them so the
        # per-request identity headers see this run's identity.
        future = loop.run_in_executor(_STREAM_EXECUTOR, contextvars.copy_context().run, _sync_stream)

        # State for tracking open tool calls and reasoning blocks
        open_calls: dict[int, dict] = {}  # block_index → {id, name, args_buffer}
        open_reasoning: set[int] = set()  # block indices that are reasoning blocks
        current_block_index: int = -1
        prompt_tokens = 0
        completion_tokens = 0
        cache_read_tokens = 0
        cache_write_tokens = 0
        stop_reason = "end_turn"
        raw_stop_reason = None

        while True:
            event = await event_queue.get()
            if event is None:
                break

            if "contentBlockStart" in event:
                block_start = event["contentBlockStart"]
                current_block_index = block_start.get("contentBlockIndex", current_block_index + 1)
                start = block_start.get("start", {})
                tool_use = start.get("toolUse")
                # reasoningContent may be stripped by old botocore as an unknown
                # tagged-union member; we also detect it lazily from delta events.
                reasoning = start.get("reasoningContent")
                if tool_use:
                    open_calls[current_block_index] = {
                        "id": tool_use["toolUseId"],
                        "name": tool_use["name"],
                        "args_buffer": "",
                    }
                    yield ToolUseStartEvent(
                        id=tool_use["toolUseId"],
                        name=tool_use["name"],
                    )
                elif reasoning is not None:
                    open_reasoning.add(current_block_index)
                    yield ReasoningStartEvent()

            elif "contentBlockDelta" in event:
                block_delta = event["contentBlockDelta"]
                idx = block_delta.get("contentBlockIndex", current_block_index)
                delta = block_delta.get("delta", {})

                if "text" in delta:
                    yield TextDeltaEvent(text=delta["text"])

                if "toolUse" in delta:
                    fragment = delta["toolUse"].get("input", "")
                    if fragment and idx in open_calls:
                        open_calls[idx]["args_buffer"] += fragment
                        yield ToolUseInputDeltaEvent(
                            id=open_calls[idx]["id"],
                            partial_json=fragment,
                        )

                if "reasoningContent" in delta:
                    rc = delta["reasoningContent"]
                    # botocore ≥1.37 exposes "text"; older raw API used "thinkingDelta"
                    text = rc.get("text", "") or rc.get("thinkingDelta", "")
                    if text:
                        # Lazily open a reasoning block if botocore stripped the start event
                        if idx not in open_reasoning:
                            open_reasoning.add(idx)
                            yield ReasoningStartEvent()
                        yield ReasoningDeltaEvent(text=text)

            elif "contentBlockStop" in event:
                idx = event["contentBlockStop"].get("contentBlockIndex", current_block_index)
                if idx in open_calls:
                    pending = open_calls[idx]
                    raw = pending["args_buffer"]
                    parsed = parse_tool_call_arguments(raw, pending["name"])
                    yield ToolUseCompleteEvent(
                        id=pending["id"],
                        name=pending["name"],
                        input=parsed,
                    )
                elif idx in open_reasoning:
                    open_reasoning.discard(idx)
                    yield ReasoningCompleteEvent(text="")

            elif "messageStop" in event:
                bedrock_stop = event["messageStop"].get("stopReason", "end_turn")
                _stop_map = {"end_turn": "end_turn", "tool_use": "tool_use", "max_tokens": "max_tokens"}
                stop_reason = _stop_map.get(bedrock_stop, "other")
                raw_stop_reason = bedrock_stop

            elif "metadata" in event:
                usage = event["metadata"].get("usage", {})
                prompt_tokens = usage.get("inputTokens", prompt_tokens)
                completion_tokens = usage.get("outputTokens", completion_tokens)
                cache_read_tokens = usage.get("cacheReadInputTokens", cache_read_tokens)
                cache_write_tokens = usage.get("cacheWriteInputTokens", cache_write_tokens)

        await future

        yield MessageStopEvent(stop_reason=stop_reason, raw_stop_reason=raw_stop_reason)
        # Converse has no TTL concept, so a write is attributed to the 5-minute
        # bucket — the rate Bedrock charges and the one that never over-bills.
        yield UsageEvent(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cache_read_tokens=int(cache_read_tokens or 0),
            cache_creation_tokens=int(cache_write_tokens or 0),
            cache_write_5m_tokens=int(cache_write_tokens or 0),
        )
        self._set_last_usage(LLMUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens))
