"""Rehydrate native tool turns from the normalized report audit records.

There is deliberately no second transcript table. ``Completion`` owns user
and assistant text, ``PlanDecision``/``CompletionBlock`` own turn grouping,
and ``ToolExecution`` owns call identity plus the bounded result projection.
This module only joins those already-canonical records into the in-memory
``Transcript`` consumed by PromptBuilderV3.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any

from app.ai.context.hidden_data import hide_data_for_replay
from app.ai.prehook import call_reason
from app.ai.context.parts import (
    Outcome,
    Tier,
    ToolCallPart,
    ToolResultPart,
    estimate_tokens,
)
from app.ai.context.transcript import Transcript
from app.ai.persisted_summary import (
    build_tool_context_summary,
    tool_context_for_replay,
)
from app.ai.context.tool_time import format_tool_duration, tool_time_prefix

# The time marker put before a replayed result (``[took 3m40s] ``).
_TIME_PREFIX_RE = re.compile(r"^\[(?:took|ran in background) [^\]]*\] ")


def _outcome(status: Any) -> Outcome:
    value = str(status or "").lower()
    if value in {"success", "completed"}:
        return Outcome.SUCCESS
    if value == "background":
        # A detached run still working. Must not fall through to
        # OUTCOME_UNKNOWN ("inspect state before retrying"): the agent would
        # read a healthy job as lost and start it again.
        return Outcome.RUNNING
    if value in {"cancelled", "canceled", "stopped", "interrupted"}:
        return Outcome.INTERRUPTED
    if value in {"error", "failed", "denied"}:
        return Outcome.DENIED if value == "denied" else Outcome.FAILED
    # A row staged before dispatch/result and encountered by a later
    # completion cannot be classified safely. Never claim it failed or retry
    # it automatically: the side effect may have happened before the process
    # died.
    return Outcome.OUTCOME_UNKNOWN


def _result_content(
    tool_execution: Any, outcome: Outcome, allow_llm_see_data: bool = True
) -> tuple[str, str | None]:
    if outcome is Outcome.RUNNING:
        body = _running_body(tool_execution)
    elif outcome is Outcome.OUTCOME_UNKNOWN:
        body = {
            "summary": (
                "The previous process ended before this call recorded a result. "
                "Its outcome is unknown; inspect current state before deciding "
                "whether a retry is safe."
            ),
            "status": "outcome_unknown",
        }
    else:
        body = getattr(tool_execution, "context_summary_json", None)
        body = tool_context_for_replay(body)
        if not isinstance(body, dict):
            raw_projection = getattr(tool_execution, "result_json", None)
            body = tool_context_for_replay(build_tool_context_summary(
                getattr(tool_execution, "tool_name", None), raw_projection
            ))
        if not isinstance(body, dict):
            body = {}
        if getattr(tool_execution, "result_summary", None) and "summary" not in body:
            body = {"summary": tool_execution.result_summary, **body}
        if getattr(tool_execution, "error_message", None) and "error" not in body:
            body = {**body, "error": tool_execution.error_message}
        if not body:
            body = {"summary": "The call completed without a stored result body."}
        if not allow_llm_see_data:
            body = hide_data_for_replay(body, getattr(tool_execution, "tool_name", None))

    content = json.dumps(body, default=str, ensure_ascii=False, separators=(",", ":"))
    digest = getattr(tool_execution, "result_summary", None)
    if not digest and isinstance(body, dict):
        digest = body.get("summary")
    if outcome is Outcome.RUNNING:
        digest = body.get("summary")
    else:
        # How long the call took, so the agent can choose wait_s and warn
        # before repeating slow work. Fast calls get no marker.
        prefix = tool_time_prefix(tool_execution)
        if prefix:
            content = prefix + content
            digest = prefix + str(digest) if digest else prefix.strip()
    return content, str(digest) if digest else None


def _running_body(tool_execution: Any) -> dict:
    """What a replayed ``background`` row says: still running, do not re-run."""
    import datetime as _dt

    background_at = getattr(tool_execution, "background_at", None)
    since = ""
    if isinstance(background_at, _dt.datetime):
        since = f" since {background_at.replace(microsecond=0).isoformat()}Z"
        started = getattr(tool_execution, "started_at", None) or background_at
        elapsed_ms = (_dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - started).total_seconds() * 1000.0
        since += f" ({format_tool_duration(elapsed_ms)} so far"
        progress = getattr(tool_execution, "progress_json", None)
        if isinstance(progress, dict) and progress.get("total"):
            since += f", {int(progress.get('done') or 0):,}/{int(progress['total']):,}"
            if progress.get("unit"):
                since += f" {progress['unit']}"
        since += ")"
    return {
        "status": "running_in_background",
        "job_id": str(getattr(tool_execution, "id", "") or ""),
        "summary": (
            f"running in background{since}; do not re-run. "
            "You will be woken when it finishes."
        ),
    }


# A prior run's result replayed in digest form keeps its handles so the data
# stays re-fetchable (read_query / read_file / read_artifact) without resending
# the payload. Bounded so a result with many ids can't grow the digest back.
_REPLAY_DIGEST_SUMMARY_CHARS = 300
_REPLAY_DIGEST_MAX_IDS = 8


def _replay_digest(content: str, digest: str | None) -> str | None:
    """``digest`` plus the result's top-level ``*_id`` / ``*_ids`` handles."""
    try:
        body = json.loads(_TIME_PREFIX_RE.sub("", content or "", count=1))
    except (TypeError, ValueError):
        body = None
    handles: list[str] = []
    if isinstance(body, dict):
        for key, value in body.items():
            if not (key.endswith("_id") or key.endswith("_ids")):
                continue
            values = value if isinstance(value, list) else [value]
            ids = [str(v) for v in values if isinstance(v, (str, int)) and str(v)]
            if ids:
                handles.append(f"{key}={','.join(ids[:_REPLAY_DIGEST_MAX_IDS])}")
    summary = (digest or "").strip()
    if len(summary) > _REPLAY_DIGEST_SUMMARY_CHARS:
        summary = summary[: _REPLAY_DIGEST_SUMMARY_CHARS - 1] + "…"
    if not summary and not handles:
        return None
    if handles:
        summary = f"{summary} [{'; '.join(handles)}]".strip()
    return summary


def build_durable_transcript(
    *,
    completions: list[Any],
    blocks_by_completion: dict[str, list[Any]],
    tool_exec_by_id: dict[str, Any],
    allow_llm_see_data: bool = True,
    digest_prior_results: bool = False,
) -> tuple[Transcript, set[str]]:
    """Build ordered, paired tool turns for the detailed message window.

    Parallel calls sharing one plan decision become one assistant turn and one
    user result turn. Legacy rows receive stable ids derived from their primary
    key, so report reloads are deterministic even before the new columns exist.

    ``digest_prior_results`` replays every successful result at
    ``Tier.DIGEST`` (summary + ids) instead of in full. Scheduled runs set it:
    each run re-fetches live data, so resending every earlier run's payload
    (an API response can be half the window) only grows the prompt run over
    run. The transcript holds prior completions only — the running
    completion is excluded — so this never touches the current run's results.
    """
    transcript = Transcript()
    represented: set[str] = set()

    for completion in completions:
        if getattr(completion, "role", None) != "system":
            continue
        blocks = blocks_by_completion.get(str(completion.id), [])
        groups: OrderedDict[tuple[str, str], list[tuple[Any, Any]]] = OrderedDict()
        blocked_execution_ids: set[str] = set()
        for block in blocks:
            execution_id = str(getattr(block, "tool_execution_id", "") or "")
            tool_execution = tool_exec_by_id.get(execution_id)
            if not execution_id or tool_execution is None:
                continue
            blocked_execution_ids.add(execution_id)
            if getattr(tool_execution, "kind", None) == "decision":
                # A decision model's choice (app.ai.prehook) is not a call the
                # planner made, and "decision" is not a tool it can call:
                # replaying it would teach the model a tool that does not
                # exist. Its effect is already in the context it shaped.
                represented.add(execution_id)
                continue
            decision_id = str(getattr(block, "plan_decision_id", "") or "")
            # Standalone tools must not collapse into one synthetic parallel
            # turn merely because they all have plan_decision_id=NULL.
            group_id = decision_id or f"standalone:{execution_id}"
            group_key = (str(getattr(block, "agent_execution_id", "") or ""), group_id)
            groups.setdefault(group_key, []).append((block, tool_execution))

        # A process can die after the decision+intent transaction but before
        # its display block is written. Include those rows too; they are the
        # most important ones to surface as outcome_unknown on the follow-up.
        unblocked_executions = [
            (execution_id, tool_execution)
            for execution_id, tool_execution in tool_exec_by_id.items()
            if execution_id not in blocked_execution_ids
            and getattr(tool_execution, "kind", None) != "decision"
            and str(getattr(tool_execution, "completion_id", "") or "")
            == str(completion.id)
        ]
        # SQL row order is not a contract. A completion can contain more than
        # one blockless decision if a worker dies while blocks are being
        # persisted, so give those groups a stable order independent of the
        # database query plan.
        unblocked_executions.sort(
            key=lambda pair: (
                str(getattr(pair[1], "started_at", "") or ""),
                getattr(pair[1], "action_index", None) is None,
                int(getattr(pair[1], "action_index", 0) or 0),
                pair[0],
            )
        )
        for execution_id, tool_execution in unblocked_executions:
            decision_id = str(
                getattr(tool_execution, "plan_decision_id", "") or ""
            )
            group_id = decision_id or f"standalone:{execution_id}"
            agent_execution_id = str(
                getattr(tool_execution, "agent_execution_id", "") or ""
            )
            synthetic_block = SimpleNamespace(
                block_index=1_000_000
                + int(getattr(tool_execution, "action_index", 0) or 0),
            )
            groups.setdefault((agent_execution_id, group_id), []).append(
                (synthetic_block, tool_execution)
            )

        for pairs in groups.values():
            pairs.sort(
                key=lambda pair: (
                    getattr(pair[1], "action_index", None) is None,
                    getattr(pair[1], "action_index", 0) or 0,
                    getattr(pair[0], "block_index", 0) or 0,
                )
            )
            calls: list[ToolCallPart] = []
            results: list[ToolResultPart] = []
            for _block, tool_execution in pairs:
                execution_id = str(tool_execution.id)
                represented.add(execution_id)
                call_id = (
                    getattr(tool_execution, "provider_call_id", None)
                    or f"legacy_call_{execution_id}"
                )
                tool_name = getattr(tool_execution, "tool_name", None) or "unknown_tool"
                calls.append(
                    ToolCallPart(
                        id=str(call_id),
                        tool_name=str(tool_name),
                        args=getattr(tool_execution, "arguments_json", None) or {},
                        signature=getattr(tool_execution, "provider_signature", None),
                        provider_name=getattr(tool_execution, "provider_name", None),
                        why=call_reason(getattr(_block, "content", None), getattr(_block, "reasoning", None)),
                    )
                )
                outcome = _outcome(getattr(tool_execution, "status", None))
                content, digest = _result_content(
                    tool_execution, outcome, allow_llm_see_data
                )
                part = ToolResultPart(
                    call_id=str(call_id),
                    tool_name=str(tool_name),
                    outcome=outcome,
                    content=content,
                    digest=digest,
                    tokens=estimate_tokens(content),
                )
                # Failures stay in full: they are small and say what went
                # wrong, which the next run needs to avoid repeating it.
                if digest_prior_results and outcome is Outcome.SUCCESS:
                    part.digest = _replay_digest(content, digest)
                    part.tier = Tier.DIGEST
                    part.tokens = estimate_tokens(part.model_text())
                results.append(part)
            if calls:
                # Assistant narration remains in MessagesSection beside the
                # user dialogue. Only native call/result parts move here, so
                # prompt text is not duplicated.
                transcript.add_assistant_step(calls=calls)
                transcript.add_tool_results(results)

    transcript.repair()
    return transcript, represented
