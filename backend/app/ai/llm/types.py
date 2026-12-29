from dataclasses import dataclass, field
from typing import Literal, Optional, Union


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Prompt caching (Anthropic native, OpenAI/Azure automatic, Bedrock-Claude).
    # cache_read_tokens: tokens served from cache (billed at provider's reduced rate).
    # cache_creation_tokens: tokens written to cache on this call (Anthropic charges
    # 1.25x normal input for these). Both are subsets of prompt_tokens conceptually,
    # though providers report them differently — see per-client _extract_usage.
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # Cache writes split by TTL. Anthropic charges 1.25x for a 5-minute entry
    # and 2x for a 1-hour one, and reports the split back on every response
    # (usage.cache_creation.ephemeral_{5m,1h}_input_tokens), so the billed rate
    # is read from the provider rather than inferred from our own config — a
    # config-derived guess silently understates the bill the moment the two
    # disagree. Their sum equals cache_creation_tokens; families with no write
    # concept leave both at 0.
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    # Reasoning / thinking tokens, billed at the OUTPUT rate and already
    # included in completion_tokens. Tracked separately so spend on thinking is
    # attributable rather than merged into ordinary output.
    reasoning_tokens: int = 0

    # OpenAI reports 30-minute and 12-hour writes inside cache_creation_tokens.
    cache_write_12h_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


@dataclass
class LLMResponse:
    text: str
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass
class ImageInput:
    """Represents an image input for vision-capable models."""
    data: str  # base64-encoded image data or URL
    media_type: str = "image/png"  # MIME type: image/png, image/jpeg, image/gif, image/webp
    source_type: Literal["base64", "url"] = "base64"


@dataclass
class ImageOutput:
    """An image *produced* by an image-generation model.

    Distinct from ``ImageInput`` (which feeds vision-capable models). ``data`` is
    always raw base64 (no ``data:`` prefix); callers persist the decoded bytes as
    a File and reference it by id. ``revised_prompt`` is the provider's rewritten
    prompt when it returns one (OpenAI image models do), else None.
    """
    data: str  # base64-encoded image bytes
    media_type: str = "image/png"
    revised_prompt: Optional[str] = None
    usage: "LLMUsage" = field(default_factory=lambda: LLMUsage())


@dataclass
class Transcription:
    """Speech turned into text by a transcription model.

    ``seconds`` is the length of the audio as the provider billed it;
    ``language`` the code it detected (None when it does not say).
    """
    text: str
    seconds: float = 0.0
    language: Optional[str] = None


# ---------------------------------------------------------------------------
# v2 streaming surface: native tool_use support
# Used by LLMClient.inference_stream_v2(). Provider-agnostic event vocabulary
# that each client maps to from its SDK's stream events.
# ---------------------------------------------------------------------------


@dataclass
class ToolSpec:
    """A tool the model can call. Mapped to provider-specific tool format by client."""
    name: str
    description: str
    input_schema: dict  # JSON Schema for the tool's arguments


@dataclass
class ToolUseBlock:
    """A completed tool call emitted by the model."""
    id: str
    name: str
    input: dict


@dataclass
class ToolResultBlock:
    """The result of executing a tool, sent back to the model on the next turn."""
    tool_use_id: str
    content: str  # Stringified tool result (JSON-stringified or plain text)
    is_error: bool = False


@dataclass
class Message:
    """A message in the conversation history.

    `content` may be a plain string (text-only) or a list of typed blocks for
    mixed text/image/tool_use/tool_result content. Blocks are dicts with a
    'type' field; the client translates them to provider-native shapes.
    """
    role: Literal["user", "assistant"]
    content: Union[str, list[dict]]


# --- Streaming events ------------------------------------------------------


@dataclass
class TextDeltaEvent:
    type: Literal["text_delta"] = "text_delta"
    text: str = ""


@dataclass
class ToolUseStartEvent:
    """Emitted when the model begins a tool call. id+name known, args streaming."""
    id: str = ""
    name: str = ""
    type: Literal["tool_use_start"] = "tool_use_start"


@dataclass
class ToolUseInputDeltaEvent:
    """A fragment of the tool's argument JSON (string, not yet parsed)."""
    id: str = ""
    partial_json: str = ""
    type: Literal["tool_use_input_delta"] = "tool_use_input_delta"


@dataclass
class ToolUseCompleteEvent:
    """The tool call is fully assembled; input is parsed JSON dict.

    `signature` is provider-specific and opaque. Gemini 3 returns a
    thought_signature on every function call and rejects the call with 400
    INVALID_ARGUMENT if it is replayed back without one, so a caller that
    builds native tool_use history must carry this through onto the
    ``tool_use`` block it stores.
    """
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)
    signature: Optional[str] = None
    type: Literal["tool_use_complete"] = "tool_use_complete"


@dataclass
class WebSearchStartEvent:
    """A provider-executed (server-side) web search has begun.

    Unlike function tools, native web search runs *inside* the provider and
    its results never reach our ToolRunner — they stream back inline. `id`
    correlates the start with its completion; `query` is usually absent at
    start (the provider populates it on the completed item)."""
    id: str = ""
    query: Optional[str] = None
    type: Literal["web_search_start"] = "web_search_start"


@dataclass
class WebSearchCompleteEvent:
    """A provider-executed web search call finished. The completed item carries
    the actual query/queries (the start event does not), so this is what we use
    to record a tool-execution row for the search."""
    id: str = ""
    query: Optional[str] = None
    queries: Optional[list] = None
    status: Optional[str] = None
    type: Literal["web_search_complete"] = "web_search_complete"


@dataclass
class WebSearchResultEvent:
    """A citation surfaced by a provider-executed web search.

    Emitted per source the model cites in its answer. OpenAI Responses sends
    these as `url_citation` annotations on the output text; Anthropic as
    citations on text blocks. Carries enough to render a footnote/link."""
    url: str = ""
    title: Optional[str] = None
    type: Literal["web_search_result"] = "web_search_result"


@dataclass
class MessageStopEvent:
    """End of the message. stop_reason normalized across providers.

    raw_stop_reason carries the provider's own value untranslated. The
    normalized vocabulary is intentionally small, so any stop reason a client
    doesn't know collapses to "other" — keeping the original alongside is what
    makes an "other" stop diagnosable downstream (planner_v3 persists it when
    a stream ends with no usable output).
    """
    stop_reason: Literal["end_turn", "tool_use", "max_tokens", "stop_sequence", "other"] = "other"
    raw_stop_reason: Optional[str] = None
    # When a provider content filter ended the message: the filter categories
    # it reported as filtered (e.g. ["jailbreak"]), so the error can name them.
    content_filter_categories: list[str] = field(default_factory=list)
    type: Literal["message_stop"] = "message_stop"


@dataclass
class UsageEvent:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # Cache writes split by the TTL the provider actually billed, and reasoning
    # tokens (a subset of output_tokens). See LLMUsage for why both are carried.
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    reasoning_tokens: int = 0
    type: Literal["usage"] = "usage"
    cache_write_12h_tokens: int = 0
    # How long the provider spent writing, from its first output to the end of
    # the stream. Set by a client that can release output later than it arrived
    # (the OpenAI-compatible one holds an answer's opening, see think_tags), so
    # a rate over the planner's own first-event time would be wrong. None: the
    # consumer's own timing is the measure.
    generation_ms: Optional[float] = None


@dataclass
class ReasoningStartEvent:
    """Provider has begun emitting a reasoning / thinking block."""
    type: Literal["reasoning_start"] = "reasoning_start"


@dataclass
class ReasoningDeltaEvent:
    """A fragment of reasoning / thinking text from the provider's
    extended-thinking stream. Anthropic emits these as `thinking_delta`
    blocks; OpenAI Responses API as `response.reasoning_summary_text.delta`;
    Gemini as `Part(thought=true)` chunks.
    """
    text: str
    type: Literal["reasoning_delta"] = "reasoning_delta"


@dataclass
class ReasoningCompleteEvent:
    """Reasoning block finished. `signature` is provider-specific (Anthropic
    returns a cryptographic signature for verification + multi-turn replay)."""
    text: str
    signature: Optional[str] = None
    type: Literal["reasoning_complete"] = "reasoning_complete"


LLMStreamEvent = Union[
    TextDeltaEvent,
    ToolUseStartEvent,
    ToolUseInputDeltaEvent,
    ToolUseCompleteEvent,
    WebSearchStartEvent,
    WebSearchCompleteEvent,
    WebSearchResultEvent,
    MessageStopEvent,
    UsageEvent,
    ReasoningStartEvent,
    ReasoningDeltaEvent,
    ReasoningCompleteEvent,
]

