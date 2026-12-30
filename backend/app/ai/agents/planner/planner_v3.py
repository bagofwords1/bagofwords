"""Planner v3 — native tool_use streaming.

Drop-in replacement for :class:`PlannerV2` that consumes structured stream events
from :meth:`LLMClient.inference_stream_v2` (tool_use blocks, text deltas, stop
reason, usage) instead of partial-JSON envelope parsing.

Public surface is intentionally identical to v2:
  - Constructor: ``PlannerV3(model, tool_catalog, usage_session_maker=...)``
  - ``async execute(planner_input, sigkill_event) -> AsyncIterator[PlannerEvent]``
  - Yields ``PlannerTokenEvent`` and ``PlannerDecisionEvent`` (partial + final)

The downstream agent loop (`agent_v2.py`) reads ``PlannerDecision`` field
accesses (``analysis_complete``, ``action.name``, ``final_answer``, etc.) and
remains unchanged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import AsyncIterator, Callable, List, Optional

from app.ai.llm.toolcall_args import coerce_arguments_to_schema, repair_mangled_arguments

logger = logging.getLogger(__name__)

# Matches the (possibly unterminated) value of the "title" argument inside a
# partial tool-input JSON stream — used to surface a connection tool's
# human-readable label token-by-token before the full input is parsed.
_STREAMING_TITLE_RE = re.compile(r'"title"\s*:\s*"((?:\\.|[^"\\])*)')


def _extract_streaming_title(buf: str) -> Optional[str]:
    """Best-effort extraction of the `title` string from a partial tool-input
    JSON buffer. Returns the decoded title so far, or None if not present yet."""
    m = _STREAMING_TITLE_RE.search(buf)
    if not m:
        return None
    raw = m.group(1)
    if raw.endswith("\\"):  # dangling escape mid-stream — drop it to decode cleanly
        raw = raw[:-1]
    try:
        return json.loads(f'"{raw}"') or None
    except Exception:
        return raw or None


class _RecordCounter:
    """Counts completed objects in the top-level ``records`` array of a
    streaming ``submit_<list>`` tool input, fed chunk by chunk.

    Brace/string aware and incremental (each chunk is scanned once), so a
    long extraction costs O(n) overall. Drives the "writing N records" line on
    the submit card while the model is still generating the arguments.
    """

    __slots__ = ("stack", "in_str", "esc", "count")

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.in_str = False
        self.esc = False
        self.count = 0

    def feed(self, chunk: str) -> int:
        for ch in chunk:
            if self.in_str:
                if self.esc:
                    self.esc = False
                elif ch == "\\":
                    self.esc = True
                elif ch == '"':
                    self.in_str = False
                continue
            if ch == '"':
                self.in_str = True
            elif ch in "{[":
                self.stack.append(ch)
            elif ch in "}]":
                if self.stack:
                    self.stack.pop()
                # {"records": [ {...}, {...} ]} — an object closing back into
                # the root-level array is one finished record.
                if ch == "}" and self.stack == ["{", "["]:
                    self.count += 1
        return self.count


from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm import LLM
from app.ai.llm.types import (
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
from app.ai.utils.token_counter import estimate_tokens_fast
from app.schemas.ai.planner import (
    Action,
    PlannerDecision,
    PlannerError,
    PlannerInput,
    PlannerMetrics,
    TokenUsage,
    ToolDescriptor,
)
from app.schemas.ai.planner_events import (
    PlannerDecisionEvent,
    PlannerEvent,
    PlannerTokenEvent,
    PlannerWebSearchEvent,
)
from app.services.usage_policy_service import UsageLimitContext

from .planner_state_v3 import PlannerStateV3
from .prompt_builder_v3 import PromptBuilderV3


def _pii_scoped_system(v3_input) -> str:
    """The system prompt as sent to the LLM.

    The chat system prompt is platform directives and org settings, so PII
    rules leave it as is (app.ai.llm.pii.context). The sub-agent and knowledge
    system prompts also carry text derived from the run (the parent's goal,
    trigger conditions), so they stay in PII scope. Marked here, at the call,
    so the built PlannerInputV3 itself stays marker-free."""
    from app.ai.llm.pii.context import pii_context

    if (v3_input.mode or "chat") in ("subagent", "knowledge"):
        return v3_input.system
    return pii_context(v3_input.system)


def _dump_planner_input(v3_input) -> None:
    """Append the exact system / user / tools payload to BOW_PLANNER_DUMP_FILE.

    Diagnostic only, off unless the env var is set. This is the ground truth for
    "what did the planner actually see" — the alternative is inferring it from
    the builder, which is what let the missing MCP schemas go unnoticed.
    """
    import os

    path = os.environ.get("BOW_PLANNER_DUMP_FILE")
    if not path:
        return
    try:
        import json as _json
        from datetime import datetime, timezone

        os.makedirs(os.path.dirname(path), exist_ok=True)
        from app.ai.llm.pii.context import strip_markers

        with open(path, "a") as fh:
            # PII context markers never reach a provider, so they are not part
            # of the payload either.
            fh.write(strip_markers(_json.dumps({
                "ts": datetime.now(timezone.utc).isoformat(),
                "system": v3_input.system,
                "messages": v3_input.messages,
                "tools": v3_input.tools,
            }, default=str, ensure_ascii=False)) + "\n")
    except Exception:
        pass


class PlannerV3:
    """Native tool_use planner. Mirrors PlannerV2's I/O contract.

    Compared to v2:
      - No partial-JSON parsing; consumes structured events from the LLM client.
      - Output token count drops dramatically because the model emits only
        tool_use args (or a final text answer), not a JSON envelope.
      - ``analysis_complete`` is derived from the message stop_reason.
      - ``plan_type`` is derived from the chosen tool's category in the
        provided tool catalog (no model output needed).
      - ``assistant_message`` is always None on v3 — pre-tool narration goes
        into ``reasoning_message``; user-facing text goes into ``final_answer``.
    """

    def __init__(
        self,
        model,
        tool_catalog: List[ToolDescriptor],
        usage_session_maker: Optional[Callable[[], "AsyncSession"]] = None,
        usage_context: Optional[UsageLimitContext] = None,
    ) -> None:
        self.llm = LLM(model, usage_session_maker=usage_session_maker, usage_context=usage_context)
        self.tool_catalog = tool_catalog
        self.prompt_builder = PromptBuilderV3()
        # Build a name -> category lookup for plan_type derivation
        self._tool_category: dict[str, Optional[str]] = {
            t.name: (t.category or ("research" if t.research_accessible else "action"))
            for t in (tool_catalog or [])
        }

    def _repair_arguments(self, tool_name: str, arguments: dict) -> dict:
        """Arguments as the model meant them when a tool-call parser split them.

        Some models (Gemma 4 via vLLM's ``gemma4`` parser) occasionally quote a
        string without their delimiter, and the parser returns valid JSON with
        members glued together or quotes kept in a value. Repaired here, where
        each call becomes an Action, so the tool, the persisted ToolExecution and
        the replayed transcript all carry the same arguments.
        """
        schema = next((t.schema for t in (self.tool_catalog or []) if t.name == tool_name), None)
        try:
            repaired, fields = repair_mangled_arguments(arguments, schema)
        except Exception:
            logger.debug("tool-call argument repair failed for %r", tool_name, exc_info=True)
            repaired, fields = arguments, []
        if fields:
            logger.warning(
                "tool-call arguments for %r repaired (a string was quoted without the "
                "model's delimiter): %s", tool_name, ", ".join(fields),
            )
        # Near-miss shapes (a list sent as its JSON text, "true" for a
        # boolean, "bar" for "bar_chart"): fixed against the schema so the
        # call runs instead of bouncing off validation for a retry. Runs for
        # every provider, but only arguments that fail the schema are touched.
        try:
            coerced, paths = coerce_arguments_to_schema(repaired, schema)
        except Exception:
            logger.debug("tool-call argument coercion failed for %r", tool_name, exc_info=True)
            return repaired
        if paths:
            logger.warning(
                "tool-call arguments for %r coerced to the schema: %s", tool_name, ", ".join(paths),
            )
        return coerced

    async def execute(
        self,
        planner_input: PlannerInput,
        sigkill_event: asyncio.Event,
        thinking: Optional[dict] = None,
    ) -> AsyncIterator[PlannerEvent]:
        v3_input = self.prompt_builder.build(planner_input)
        _dump_planner_input(v3_input)

        state = PlannerStateV3(
            input=v3_input,
            start_time=time.monotonic(),
        )

        # Estimate prompt tokens up front (cheap, used for telemetry only)
        prompt_text = (
            v3_input.system
            + "\n"
            + (v3_input.messages[0]["content"] if v3_input.messages else "")
        )
        prompt_tokens_est = estimate_tokens_fast(prompt_text)
        completion_tokens = 0

        # Reify Pydantic Message dicts back to dataclass Message for client
        messages = [Message(role=m["role"], content=m["content"]) for m in v3_input.messages]
        tools = [
            ToolSpec(
                name=t["name"],
                description=t["description"],
                input_schema=t["input_schema"],
            )
            for t in v3_input.tools
        ]

        # Forced build: a build was asked for and the turn tried to end in
        # text. Offer only the build tools (and clarify, the honest exit) and
        # require a tool call. Thinking is off for this call: Anthropic does
        # not allow a required tool together with extended thinking.
        require_tool = False
        forced = [n for n in (planner_input.forced_tools or []) if any(t.name == n for t in tools)]
        if forced:
            tools = [t for t in tools if t.name in forced]
            thinking = {"type": "disabled"}
            require_tool = True

        # Per-tool accumulators. Anthropic supports multiple tool_use blocks
        # per response (parallel tool calls); we now collect ALL of them so
        # the agent loop can dispatch each. Indexed by tool_use_id so
        # ToolUseStart and ToolUseComplete events can match up reliably even
        # when the model emits them out of order.
        completed_actions: list[Action] = []
        action_id_index: dict[str, int] = {}  # tool_use_id -> index in completed_actions
        # Indexes in completed_actions still holding a ToolUseStart placeholder:
        # a tool call whose arguments never finished streaming.
        unfinished_actions: set[int] = set()
        input_buffers: dict[str, str] = {}  # tool_use_id -> accumulated partial input JSON
        record_counters: dict[str, _RecordCounter] = {}  # tool_use_id -> submit_<list> progress
        stop_reason: Optional[str] = None
        raw_stop_reason: Optional[str] = None
        content_filter_categories: list[str] = []
        # Stream forensics: how many events of each type the adapter surfaced.
        # A stream can legally end with nothing but a stop + usage (provider
        # refusals, stop reasons or content-block types the adapter doesn't
        # know) — when that happens, this mix plus the raw stop reason is the
        # only evidence of what actually came back, so it rides along on the
        # empty_response error below instead of being dropped.
        event_type_counts: dict[str, int] = {}
        final_prompt_tokens = prompt_tokens_est
        final_completion_tokens = 0
        final_cache_read_tokens = 0
        final_cache_creation_tokens = 0
        generation_ms: Optional[float] = None

        try:
            async for evt in self.llm.inference_stream_v2(
                model_id=None,  # LLM facade resolves from self.llm.model
                messages=messages,
                system=_pii_scoped_system(v3_input),
                tools=tools,
                images=v3_input.images,
                thinking=thinking,
                web_search=planner_input.web_search_enabled,
                web_search_domains=planner_input.web_search_domains or None,
                disable_parallel_tools=not planner_input.parallel_tools_enabled,
                require_tool=require_tool,
                usage_scope="planner",
                usage_scope_ref_id=None,
                prompt_tokens_estimate=prompt_tokens_est,
            ):
                _etype = getattr(evt, "type", None) or evt.__class__.__name__
                event_type_counts[_etype] = event_type_counts.get(_etype, 0) + 1

                if sigkill_event is not None and sigkill_event.is_set():
                    break

                if isinstance(evt, TextDeltaEvent):
                    if state.first_token_time is None:
                        state.first_token_time = time.monotonic()
                    if state.saw_tool_use:
                        # Anthropic occasionally emits text after a tool_use block;
                        # ignore (we already have an action chosen).
                        continue
                    if state.reasoning_start_time is None:
                        state.reasoning_start_time = time.monotonic()
                    state.reasoning_buffer += evt.text
                    state.final_buffer += evt.text  # collapses if no tool follows
                    completion_tokens += estimate_tokens_fast(evt.text)
                    yield PlannerTokenEvent(type="planner.tokens", delta=evt.text)
                    yield PlannerDecisionEvent(
                        type="planner.decision.partial",
                        data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                    )
                    continue

                if isinstance(evt, ToolUseStartEvent):
                    state.saw_tool_use = True
                    if state.reasoning_end_time is None:
                        state.reasoning_end_time = time.monotonic()
                    if state.first_token_time is None:
                        state.first_token_time = time.monotonic()
                    # Append a placeholder action; ToolUseComplete will fill its arguments.
                    placeholder = Action(
                        type="tool_call", name=evt.name, arguments={}, id=evt.id or None,
                    )
                    completed_actions.append(placeholder)
                    unfinished_actions.add(len(completed_actions) - 1)
                    if evt.id:
                        action_id_index[evt.id] = len(completed_actions) - 1
                    yield PlannerDecisionEvent(
                        type="planner.decision.partial",
                        data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                    )
                    continue

                if isinstance(evt, ToolUseInputDeltaEvent):
                    # Stream the human-readable `title` argument as the model
                    # generates it, so the UI paints the tool's live label
                    # token-by-token. The frontend reads action.arguments.title
                    # off decision.partial (see reports/[id]/index.vue). The full,
                    # authoritative arguments still arrive parsed at
                    # ToolUseCompleteEvent, which overwrites this placeholder.
                    if evt.id and evt.partial_json:
                        input_buffers[evt.id] = input_buffers.get(evt.id, "") + evt.partial_json
                        idx = action_id_index.get(evt.id)
                        name = completed_actions[idx].name if idx is not None else None
                        if idx is not None and isinstance(name, str) and name.startswith("submit_"):
                            counter = record_counters.setdefault(evt.id, _RecordCounter())
                            before = counter.count
                            n = counter.feed(evt.partial_json)
                            if n != before:
                                completed_actions[idx].arguments["_progress"] = {"records": n}
                                yield PlannerDecisionEvent(
                                    type="planner.decision.partial",
                                    data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                                )
                        elif idx is not None:
                            title = _extract_streaming_title(input_buffers[evt.id])
                            if title and completed_actions[idx].arguments.get("title") != title:
                                completed_actions[idx].arguments["title"] = title
                                yield PlannerDecisionEvent(
                                    type="planner.decision.partial",
                                    data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                                )
                    continue

                if isinstance(evt, ReasoningStartEvent):
                    if state.first_token_time is None:
                        state.first_token_time = time.monotonic()
                    if state.reasoning_start_time is None:
                        state.reasoning_start_time = time.monotonic()
                    continue

                if isinstance(evt, ReasoningDeltaEvent):
                    if state.first_token_time is None:
                        state.first_token_time = time.monotonic()
                    state.thinking_buffer += evt.text
                    completion_tokens += estimate_tokens_fast(evt.text)
                    # Emit a decision.partial so agent_v2's plan_streamer paints
                    # the streaming reasoning into the UI's thinking-box. The
                    # streamer reads decision.reasoning_message — see
                    # _build_decision below.
                    yield PlannerDecisionEvent(
                        type="planner.decision.partial",
                        data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                    )
                    continue

                if isinstance(evt, ReasoningCompleteEvent):
                    # Buffer is already filled by deltas. Mark reasoning end so
                    # metrics (thinking_ms) reflect the full block duration.
                    if state.reasoning_end_time is None:
                        state.reasoning_end_time = time.monotonic()
                    continue

                if isinstance(evt, WebSearchStartEvent):
                    # Provider-executed search begins. We record the tool on
                    # completion (when the query is available), so just keep
                    # timing here — no thinking-box text (it renders as a tool).
                    if state.first_token_time is None:
                        state.first_token_time = time.monotonic()
                    state.web_search_count += 1
                    continue

                if isinstance(evt, WebSearchCompleteEvent):
                    # Surface the finished search to the agent so it creates a
                    # tool-execution record + block (renders like other tools).
                    yield PlannerWebSearchEvent(
                        type="planner.web_search",
                        id=evt.id or f"ws_{state.web_search_count}",
                        query=evt.query,
                        queries=list(evt.queries) if evt.queries else None,
                        status=evt.status,
                    )
                    continue

                if isinstance(evt, WebSearchResultEvent):
                    # Collect citations (deduped by URL, order preserved). The
                    # model also inlines these as markdown links in its answer;
                    # we keep a copy to render a Sources footer for the audit.
                    if evt.url and not any(u == evt.url for _, u in state.web_search_citations):
                        state.web_search_citations.append((evt.title or evt.url, evt.url))
                    continue

                if isinstance(evt, ToolUseCompleteEvent):
                    finished = Action(
                        type="tool_call",
                        name=evt.name,
                        arguments=self._repair_arguments(evt.name, evt.input or {}),
                        # Keep the provider's id and any opaque signature —
                        # a transcript has to replay exactly what was issued.
                        id=evt.id or None,
                        signature=getattr(evt, "signature", None),
                        provider=getattr(
                            getattr(getattr(self.llm, "model", None), "provider", None),
                            "provider_type", None,
                        ),
                    )
                    # Replace placeholder by tool_use_id when possible; fall
                    # back to "last placeholder for this name" or append.
                    idx = action_id_index.get(evt.id) if evt.id else None
                    if idx is not None and 0 <= idx < len(completed_actions):
                        completed_actions[idx] = finished
                        unfinished_actions.discard(idx)
                    else:
                        # Best-effort: replace last placeholder with empty args + matching name
                        replaced = False
                        for i in range(len(completed_actions) - 1, -1, -1):
                            a = completed_actions[i]
                            if a.name == evt.name and not a.arguments:
                                completed_actions[i] = finished
                                unfinished_actions.discard(i)
                                replaced = True
                                break
                        if not replaced:
                            completed_actions.append(finished)
                    yield PlannerDecisionEvent(
                        type="planner.decision.partial",
                        data=self._build_decision(state, completed_actions, stop_reason, is_final=False),
                    )
                    continue

                if isinstance(evt, MessageStopEvent):
                    stop_reason = evt.stop_reason
                    raw_stop_reason = getattr(evt, "raw_stop_reason", None) or evt.stop_reason
                    content_filter_categories = list(getattr(evt, "content_filter_categories", None) or [])
                    continue

                if isinstance(evt, UsageEvent):
                    final_prompt_tokens = evt.input_tokens or final_prompt_tokens
                    final_completion_tokens = evt.output_tokens or final_completion_tokens
                    if evt.cache_read_tokens:
                        final_cache_read_tokens = evt.cache_read_tokens
                    if evt.cache_creation_tokens:
                        final_cache_creation_tokens = evt.cache_creation_tokens
                    if evt.generation_ms is not None:
                        generation_ms = evt.generation_ms
                    continue

        except Exception as exc:
            logger.warning(
                "[planner_v3] stream loop failed: %r (thinking=%s)",
                exc, thinking,
            )
            # Classify HERE, while the typed exception object still exists.
            # str(exc) loses response metadata (botocore's HTTPStatusCode,
            # SDK .status_code attrs), so downstream re-classification of the
            # bare string misfires for providers whose stringified errors
            # carry no parsable status (Bedrock most of all). The agent
            # prefers this payload over re-classifying (agent_v2
            # stream_error handling); absent it, behavior is unchanged.
            _llm_error = None
            try:
                from app.ai.llm.errors import classify as _classify
                _model = getattr(self.llm, "model", None)
                _llm_error = _classify(
                    exc,
                    provider=getattr(getattr(_model, "provider", None), "provider_type", None) or "unknown",
                    model=getattr(_model, "model_id", None),
                ).to_dict()
            except Exception:
                _llm_error = None
            err = PlannerError(
                code="stream_error",
                message=str(exc),
                details={"llm_error": _llm_error} if _llm_error else None,
            )
            decision = PlannerDecision(
                analysis_complete=False,
                streaming_complete=True,
                error=err,
            )
            yield PlannerDecisionEvent(type="planner.decision.final", data=decision)
            return

        # If reasoning never ended (no tool call), close it now
        if state.reasoning_start_time and state.reasoning_end_time is None:
            state.reasoning_end_time = time.monotonic()


        # A forced call may still name a tool it was not offered (seen with
        # Haiku: a create_data from earlier in the transcript). Never dispatch
        # it: return an error so the agent retries, still forced.
        if forced:
            _offered = {t.name for t in tools}
            _stray = [a.name for a in completed_actions if getattr(a, "name", None) not in _offered]
            if _stray:
                logger.warning("[planner_v3] forced call named tools it was not offered: %s", _stray)
                yield PlannerDecisionEvent(type="planner.decision.final", data=PlannerDecision(
                    analysis_complete=False,
                    streaming_complete=True,
                    error=PlannerError(
                        code="tool_not_offered",
                        message=("Only " + ", ".join(sorted(_offered)) + " can be called now; "
                                 + ", ".join(sorted(set(_stray))) + " is not available for this step."),
                    ),
                ))
                return

        # Emit final decision with metrics
        final_decision = self._build_decision(
            state,
            completed_actions,
            stop_reason,
            is_final=True,
            prompt_tokens=final_prompt_tokens or prompt_tokens_est,
            completion_tokens=final_completion_tokens or completion_tokens,
            cache_read_tokens=final_cache_read_tokens,
            cache_creation_tokens=final_cache_creation_tokens,
            generation_ms=generation_ms,
        )

        # The provider's safety filter cut the response (OpenAI / Azure
        # finish_reason "content_filter", normalized to "other" upstream).
        # Whatever text or partial tool calls came before the cut are not a
        # valid turn, and finalizing them as "success" hides the cause from the
        # user. Surface it as a classified content_filter LLM error:
        # the agent fails the turn at once, naming the filter.
        if final_decision.error is None and (raw_stop_reason or "").strip().lower() == "content_filter":
            from app.ai.llm.errors import LLMError
            _model = getattr(self.llm, "model", None)
            _llm_error = LLMError(
                code="content_filter",
                provider=getattr(getattr(_model, "provider", None), "provider_type", None) or "unknown",
                model=getattr(_model, "model_id", None),
                summary=(
                    f"The model provider's content filter blocked this turn ({', '.join(content_filter_categories)})"
                    if content_filter_categories
                    else "The model provider's content filter blocked this turn"
                ),
                provider_message="finish_reason=content_filter",
            ).to_dict()
            final_decision.analysis_complete = False
            final_decision.error = PlannerError(
                code="stream_error",
                message="The model provider's content filter blocked this turn (finish_reason=content_filter)",
                details={
                    "llm_error": _llm_error,
                    "stop_reason": stop_reason,
                    "raw_stop_reason": raw_stop_reason,
                    "content_filter_categories": content_filter_categories,
                },
            )

        # The model ran out of output before finishing its reply: max_tokens
        # is shared by thinking, text and tool arguments, and at the deepest
        # efforts thinking alone can use all of it. What came back is thinking
        # with nothing after it, a cut-off answer, or a tool call whose
        # arguments stop mid-JSON — none of it a turn to act on. Without this
        # it reaches the agent as "no action" (or a tool call with partial
        # arguments) and the identical request is replayed. A turn whose tool
        # calls all completed is kept: the cut came after them.
        if (
            final_decision.error is None
            and stop_reason == "max_tokens"
            and (not completed_actions or unfinished_actions)
            and not (sigkill_event is not None and sigkill_event.is_set())
        ):
            final_decision.analysis_complete = False
            final_decision.error = PlannerError(
                code="output_limit",
                message=(
                    "The model reached its output limit before finishing its reply"
                    + (" (it was still thinking)" if not (final_decision.assistant_message or "").strip() and not completed_actions else "")
                    + "; stop_reason=max_tokens"
                ),
                details={
                    "stop_reason": stop_reason,
                    "raw_stop_reason": raw_stop_reason,
                    "completion_tokens": final_completion_tokens or completion_tokens,
                    "stream_event_counts": event_type_counts,
                },
            )

        # A safety classifier declined the request mid-reply (Anthropic
        # stop_reason "refusal", normalized to "other" upstream). Nothing
        # usable came back, and replaying the same request at the same effort
        # was refused again every time it was observed, so name it instead of
        # letting the agent count it as an anonymous no-action reply. The
        # agent retries one effort level lower (see agent_v2).
        if (
            final_decision.error is None
            and (raw_stop_reason or "").strip().lower() == "refusal"
            and not completed_actions
            and not (sigkill_event is not None and sigkill_event.is_set())
        ):
            final_decision.analysis_complete = False
            final_decision.error = PlannerError(
                code="refusal",
                message=(
                    "The model provider's safety classifier declined this step"
                    + (f" ({', '.join(content_filter_categories)})" if content_filter_categories else "")
                    + "; stop_reason=refusal"
                ),
                details={
                    "stop_reason": stop_reason,
                    "raw_stop_reason": raw_stop_reason,
                    "refusal_categories": content_filter_categories,
                    "completion_tokens": final_completion_tokens or completion_tokens,
                    "stream_event_counts": event_type_counts,
                },
            )

        # A stream that produced NO semantic output — no text, no reasoning,
        # no tool call, no web search — is never a valid planner turn, whatever
        # the stop reason. Without this check it folds into a schema-valid,
        # error-free, completely empty decision, and the agent loop has nothing
        # to retry on: it replays the identical prompt and gets the identical
        # empty stream until the step limit (observed in production as 100
        # blank decisions / ~450k prompt tokens finalized as "success").
        # Typical trigger: a stop reason the adapter doesn't recognize (OpenAI
        # "content_filter", Anthropic "refusal") normalized to "other", with
        # the response body empty or made of dropped block types. Surfacing it
        # as a typed error routes it into the agent's existing bounded
        # retry-then-fail flow, with the evidence preserved.
        if (
            final_decision.error is None
            and not completed_actions
            and not (final_decision.assistant_message or "").strip()
            and not (final_decision.reasoning_message or "").strip()
            and state.web_search_count == 0
            and not (sigkill_event is not None and sigkill_event.is_set())
        ):
            final_decision.analysis_complete = False  # an empty turn is never terminal
            final_decision.error = PlannerError(
                code="empty_response",
                message=(
                    "The model returned no output (no text, no tool call, no answer); "
                    f"stop_reason={raw_stop_reason or stop_reason or 'none'}"
                ),
                details={
                    "stop_reason": stop_reason,
                    "raw_stop_reason": raw_stop_reason,
                    "stream_event_counts": event_type_counts,
                },
            )
        # A reply that carried reasoning but neither a tool call nor text is
        # not an empty_response (the reasoning is real output), so nothing
        # above records why it stopped. Log it: the stop reason is the only
        # evidence when the agent later gives up with no_progress.
        if (
            final_decision.error is None
            and not completed_actions
            and not (final_decision.assistant_message or "").strip()
            and (final_decision.reasoning_message or "").strip()
        ):
            logger.warning(
                "[planner] reply had reasoning but no tool call or answer; "
                "stop_reason=%s raw_stop_reason=%s categories=%s completion_tokens=%s events=%s",
                stop_reason, raw_stop_reason, content_filter_categories,
                final_completion_tokens, event_type_counts,
            )
        yield PlannerDecisionEvent(type="planner.decision.final", data=final_decision)

    # ------------------------------------------------------------------
    # Decision construction
    # ------------------------------------------------------------------

    def _build_decision(
        self,
        state: PlannerStateV3,
        actions: list[Action],
        stop_reason: Optional[str],
        is_final: bool,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        generation_ms: Optional[float] = None,
    ) -> PlannerDecision:
        # First action drives single-action SSE compatibility (UI streaming kickoff).
        first_action: Optional[Action] = actions[0] if actions else None

        # analysis_complete: stop_reason="end_turn" AND no actions emitted
        analysis_complete = (stop_reason == "end_turn") and (not actions)

        # plan_type: derived from the FIRST tool's category. With multi-tool
        # responses, the loop iterates all of them; the plan_type tag is
        # primarily a per-block label so first-action's category is fine.
        plan_type: Optional[str] = None
        if first_action is not None:
            cat = self._tool_category.get(first_action.name)
            if cat in ("research", "action"):
                plan_type = cat
            else:
                plan_type = "action"  # default for unknown tools

        # All assistant text — pre-tool or end_turn — flows into assistant_message.
        # Distinction "is this final" lives on analysis_complete.
        # final_answer is kept on the schema for v2 compatibility but is None
        # on v3. reasoning_message carries provider-native extended-thinking
        # text (Anthropic thinking blocks) when the caller opted in via the
        # ``thinking`` config; otherwise it stays None.
        assistant_message: Optional[str] = state.reasoning_buffer.strip() or None
        reasoning_message: Optional[str] = state.thinking_buffer.strip() or None

        metrics: Optional[PlannerMetrics] = None
        if is_final and state.start_time is not None:
            now = time.monotonic()
            total_ms = (now - state.start_time) * 1000.0
            first_token_ms = None
            if state.first_token_time:
                first_token_ms = (state.first_token_time - state.start_time) * 1000.0
            thinking_ms = None
            if state.reasoning_start_time and state.reasoning_end_time:
                thinking_ms = (state.reasoning_end_time - state.reasoning_start_time) * 1000.0
            metrics = PlannerMetrics(
                first_token_ms=round(first_token_ms, 2) if first_token_ms else None,
                thinking_ms=round(thinking_ms, 2) if thinking_ms is not None else None,
                total_duration_ms=round(total_ms, 2),
                generation_ms=round(generation_ms, 2) if generation_ms is not None else None,
                token_usage=TokenUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    cache_read_tokens=cache_read_tokens or None,
                    cache_creation_tokens=cache_creation_tokens or None,
                ) if is_final else None,
            )

        try:
            return PlannerDecision(
                analysis_complete=analysis_complete,
                plan_type=plan_type,
                reasoning_message=reasoning_message,  # provider-native thinking, when enabled
                assistant_message=assistant_message,
                action=first_action,
                actions=list(actions),
                final_answer=None,             # v3: collapsed into assistant_message
                streaming_complete=is_final,
                metrics=metrics,
                web_search_citations=(
                    [{"title": t, "url": u} for t, u in state.web_search_citations]
                    if is_final else []
                ),
            )
        except Exception as exc:
            logger.warning(
                "[planner_v3] decision build failed (is_final=%s): %r",
                is_final, exc,
            )
            return PlannerDecision(
                analysis_complete=False,
                streaming_complete=is_final,
                error=PlannerError(
                    code="validation_error" if is_final else "partial_validation",
                    message=str(exc),
                ),
                metrics=metrics,
            )
