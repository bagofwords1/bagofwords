"""The deepest efforts (xhigh / max) and the model's output limit.

max_tokens is shared by thinking, text and tool arguments. Above "high" a
Claude model can spend the whole default limit thinking and stop before it
writes a tool call or an answer; a tool's own model call at that level can
outlive the tool runner's timeout. These tests pin the three boundaries that
keep a deep-effort turn from stalling: tools run at a capped effort, deep
adaptive requests get more room, and a reply cut off by the limit is a typed
planner error, never something to act on.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.ai.llm.clients.anthropic_client import Anthropic
from app.ai.llm.reasoning import (
    DEEP_EFFORT_MAX_TOKENS, _effort_to_thinking_config, clamp_effort, lower_effort,
    native_efforts, tool_effort,
)
from app.ai.llm.types import (
    Message, MessageStopEvent, ReasoningDeltaEvent, TextDeltaEvent, ToolSpec,
    ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
)
from app.utils.reasoning_effort import EFFORT_ORDER

TOOL = ToolSpec(name="lookup", description="Look something up.",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}})
ADAPTIVE_MODELS = ["claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-6", "claude-fable-5-2", "claude-opus-4-6"]
DEFAULT_MAX_TOKENS = 32768


# ── tools run at a capped effort ──────────────────────────────────────────

@pytest.mark.parametrize("effort", [e for e in EFFORT_ORDER if e != "none"])
def test_tool_effort_never_exceeds_high(effort):
    capped = tool_effort(effort)
    assert EFFORT_ORDER.index(capped) <= EFFORT_ORDER.index("high")
    # Levels at or below the ceiling are the user's choice and pass through.
    if EFFORT_ORDER.index(effort) <= EFFORT_ORDER.index("high"):
        assert capped == effort


@pytest.mark.parametrize("unset", [None, "", "off"])
def test_tool_effort_keeps_an_unset_or_off_choice(unset):
    assert tool_effort(unset) == unset


# ── the retry after an output-limit stop runs lower ───────────────────────

@pytest.mark.parametrize("model_id", ADAPTIVE_MODELS)
@pytest.mark.parametrize("effort", ["medium", "high", "xhigh", "max"])
def test_lower_effort_really_runs_lower_on_the_model(model_id, effort):
    """What matters is the level the model runs at after clamping: on a model
    without xhigh, a retry at "xhigh" would snap back up to max."""
    efforts = native_efforts(model_id)
    before = clamp_effort(effort, efforts)
    after = clamp_effort(lower_effort(effort), efforts)
    assert EFFORT_ORDER.index(after) < EFFORT_ORDER.index(before)


@pytest.mark.parametrize("effort", [None, "", "off", "low", "minimal"])
def test_lower_effort_has_nothing_below_the_floor(effort):
    assert lower_effort(effort) is None


# ── deep adaptive requests get more room ──────────────────────────────────

class _Sent(Exception):
    pass


def _streamed_request(model_id, level, **attrs):
    client = Anthropic.__new__(Anthropic)
    client.max_tokens = DEFAULT_MAX_TOKENS
    client.temperature = 0.3
    for k, v in attrs.items():
        setattr(client, k, v)

    class _Messages:
        async def create(self, **kwargs):
            raise _Sent(kwargs)

    client.async_client = SimpleNamespace(messages=_Messages())

    async def run():
        try:
            async for _ in client.inference_stream_v2(
                model_id, [Message(role="user", content="hi")], tools=[TOOL],
                thinking=_effort_to_thinking_config(level, model_id),
            ):
                pass
        except _Sent as sent:
            return sent.args[0]

    return asyncio.run(run())


@pytest.mark.parametrize("model_id", ADAPTIVE_MODELS)
@pytest.mark.parametrize("level", ["xhigh", "max"])
def test_deep_effort_gets_more_output_room_than_the_default(model_id, level):
    assert _streamed_request(model_id, level)["max_tokens"] > DEFAULT_MAX_TOKENS


@pytest.mark.parametrize("model_id", ADAPTIVE_MODELS)
@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_other_efforts_keep_the_default_output_limit(model_id, level):
    assert _streamed_request(model_id, level)["max_tokens"] == DEFAULT_MAX_TOKENS


@pytest.mark.parametrize("model_cap", [40000, 48000, 128000, 200000])
def test_deep_effort_never_asks_for_more_than_the_model_allows(model_cap):
    sent = _streamed_request("claude-sonnet-5-5", "max", max_output_tokens=model_cap)["max_tokens"]
    assert DEFAULT_MAX_TOKENS < sent <= min(model_cap, DEEP_EFFORT_MAX_TOKENS)


def test_one_shot_requests_keep_the_default_limit():
    """A non-streaming request that large would outlive the HTTP timeout."""
    client = Anthropic.__new__(Anthropic)
    client.max_tokens = DEFAULT_MAX_TOKENS
    kwargs = {"max_tokens": DEFAULT_MAX_TOKENS}
    client._apply_reasoning("claude-sonnet-5-5", kwargs, _effort_to_thinking_config("max", "claude-sonnet-5-5"))
    assert kwargs["max_tokens"] == DEFAULT_MAX_TOKENS


# ── a reply cut off by the limit is a typed planner error ─────────────────

def _planner(stream):
    from app.ai.agents.planner.planner_v3 import PlannerV3
    from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3

    planner = PlannerV3.__new__(PlannerV3)  # skip __init__ (constructs a real LLM)
    planner.tool_catalog = []
    planner.prompt_builder = PromptBuilderV3()
    planner._tool_category = {}
    planner.llm = SimpleNamespace(
        model=SimpleNamespace(model_id="any-model", provider=SimpleNamespace(provider_type="custom")),
        inference_stream_v2=stream,
    )
    return planner


def _final(events):
    from app.schemas.ai.planner import PlannerInput

    async def stream(**kwargs):
        for e in events:
            yield e

    async def run():
        final = None
        async for evt in _planner(stream).execute(PlannerInput(user_message="hi"), sigkill_event=asyncio.Event()):
            if getattr(evt, "type", "") == "planner.decision.final":
                final = evt.data
        return final

    final = asyncio.run(run())
    assert final is not None, "expected a final decision event"
    return final


def _stop(reason, raw=None, output_tokens=32768):
    return [MessageStopEvent(stop_reason=reason, raw_stop_reason=raw or reason),
            UsageEvent(input_tokens=900, output_tokens=output_tokens)]


CUT_OFF_REPLIES = {
    "thinking only": [ReasoningDeltaEvent(text="Let me consider every edge case…")],
    "answer cut mid-sentence": [TextDeltaEvent(text="The top cohort is")],
    "tool call cut mid-arguments": [ToolUseStartEvent(id="t1", name="lookup")],
    "second tool call cut": [
        ToolUseStartEvent(id="t1", name="lookup"),
        ToolUseCompleteEvent(id="t1", name="lookup", input={"q": "a"}),
        ToolUseStartEvent(id="t2", name="lookup"),
    ],
}


@pytest.mark.parametrize("events", CUT_OFF_REPLIES.values(), ids=CUT_OFF_REPLIES.keys())
@pytest.mark.parametrize("raw", ["max_tokens", "length"])  # Anthropic / OpenAI spelling
def test_reply_cut_off_by_the_output_limit_is_an_error(events, raw):
    final = _final(events + _stop("max_tokens", raw))
    assert final.error is not None and final.error.code == "output_limit"
    assert final.analysis_complete is False
    assert (final.error.details or {}).get("raw_stop_reason") == raw


def test_complete_tool_calls_survive_a_late_output_limit():
    """The cut came after every tool call finished: the turn is usable."""
    final = _final([
        ToolUseStartEvent(id="t1", name="lookup"),
        ToolUseCompleteEvent(id="t1", name="lookup", input={"q": "a"}),
    ] + _stop("max_tokens"))
    assert final.error is None
    assert [a.arguments for a in final.actions] == [{"q": "a"}]


@pytest.mark.parametrize("events,reason", [
    ([TextDeltaEvent(text="Done.")], "end_turn"),
    ([ReasoningDeltaEvent(text="hm"), ToolUseStartEvent(id="t1", name="lookup"),
      ToolUseCompleteEvent(id="t1", name="lookup", input={"q": "a"})], "tool_use"),
])
def test_ordinary_stops_are_not_output_limit_errors(events, reason):
    assert _final(events + _stop(reason, output_tokens=120)).error is None


# ── a classifier refusal is a typed planner error too ─────────────────────

def _refusal(categories=()):
    return [MessageStopEvent(stop_reason="other", raw_stop_reason="refusal",
                             content_filter_categories=list(categories)),
            UsageEvent(input_tokens=900, output_tokens=2351)]


@pytest.mark.parametrize("events", [
    [ReasoningDeltaEvent(text="Weighing a fourth candidate…")],  # the shape seen live
    [],
    [TextDeltaEvent(text="The top cohort is")],
], ids=["thinking only", "nothing", "partial text"])
def test_reply_ended_by_a_refusal_is_an_error_naming_the_classifier(events):
    final = _final(events + _refusal(["reasoning_extraction"]))
    assert final.error is not None and final.error.code == "refusal"
    assert final.analysis_complete is False
    assert "reasoning_extraction" in final.error.message
    assert (final.error.details or {}).get("refusal_categories") == ["reasoning_extraction"]


def test_refusal_without_a_category_is_still_a_refusal_error():
    final = _final([ReasoningDeltaEvent(text="hm")] + _refusal())
    assert final.error is not None and final.error.code == "refusal"


@pytest.mark.parametrize("delta,expected", [
    (SimpleNamespace(stop_details={"category": "reasoning_extraction"}), ["reasoning_extraction"]),
    (SimpleNamespace(stop_details=SimpleNamespace(category="cyber")), ["cyber"]),
    # The pinned SDK predates stop_details: it arrives as an extra field.
    (SimpleNamespace(model_extra={"stop_details": {"category": "bio"}}), ["bio"]),
    (SimpleNamespace(stop_details=None, model_extra={}), []),
    (SimpleNamespace(), []),
])
def test_anthropic_refusal_category_is_read_from_stop_details(delta, expected):
    from app.ai.llm.clients.anthropic_client import _refusal_categories
    assert _refusal_categories(delta) == expected
