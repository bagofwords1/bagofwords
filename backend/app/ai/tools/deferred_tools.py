"""Built-in tools kept out of the native tool list, reached with ``search_tools``.

Off unless the organization turns on ``defer_builtin_tools`` (AI settings);
``BOW_DEFERRED_TOOLS`` (0/1) overrides that for the whole server.

Every tool in the planner's catalog is sent to the model as a full definition
(description + JSON schema) on every turn. Most runs never touch a long tail
of them: scheduling, email, broadcasts, sharing, image generation and, in
training, the eval-run lifecycle and starter prompts. Those are marked
``deferred`` on their :class:`ToolDescriptor`; the planner then:

- leaves them out of the native tool list (``_tool_specs_from_catalog``),
- names each with a one-line summary in the system prompt (``<more_tools>``),
- finds the full schema with ``search_tools`` and calls it with ``call_tool``,
  which the agent rewrites to the real tool before dispatch, so policy,
  permissions, audit and the UI see the built-in tool itself.

A deferred tool stays in the catalog, so every check that asks "is this tool
offered?" (prompt sections, unknown-tool suggestions, sub-agent profiles) is
unchanged. The set is fixed per mode and run kind, never per turn, so the
tool list stays byte-stable for prompt caching.

Conditional (``CONDITIONAL``): edit_artifact, edit_doc, edit_note,
read_query and describe_entity are deferred only while there is nothing for
them to act on (no artifact, doc, note or query in the conversation, no saved
query on its agents), and join the tool list the step their condition holds.

Not deferred:
- tools the system prompt makes part of a common workflow (data, artifacts,
  docs, browser verification, instructions, memory, notify, sandbox when the
  org turned it on, MCP resources when MCP is on);
- anything in automated runs (scheduled runs, webhooks, wait wakes,
  check-ins, sub-agent turns): those run a known task, often exactly the
  tool a human turn would defer (send_email for a scheduled report);
- sub-agents, whose profiles are already small.
"""

from __future__ import annotations

import os
import re
from typing import FrozenSet, Iterable, Optional

# Deferred in every interactive mode.
_COMMON = frozenset({
    "create_scheduled_task",
    "edit_scheduled_task",
    "cancel_scheduled_task",
    "wait",
    "cancel_wait",
    "send_email",
    "create_broadcast",
    "run_broadcast",
    "artifact_settings",
    "manage_artifact_resources",
    "generate_image",
    "write_csv",
    "request_agent_signin",
    "delete_list_rows",
    "read_artifact_activity",
})

# Training mode adds the eval-run lifecycle and starter prompts. create_eval
# and search_evals stay native: they are how a training session starts.
_TRAINING = frozenset({
    "edit_eval",
    "run_eval",
    "stop_eval_run",
    "get_eval_run",
    "get_eval_runs",
    "create_prompt",
    "edit_prompt",
    "search_prompts",
})

# Tools that only have something to act on once it exists in the
# conversation: native from then on, deferred until then. The prompt names
# them with their condition (stable whichever way it goes), so the system
# prompt never changes when one joins the tool list mid-run.
CONDITIONAL = {
    "edit_artifact": "an artifact exists in this conversation",
    "edit_doc": "a doc exists in this conversation",
    "edit_note": "a note exists in this conversation",
    "read_query": "a query exists in this conversation (after create_data)",
    "describe_entity": "the conversation's agents have saved queries",
}

# The tools that reach deferred ones. Without both, nothing is deferred.
GATEWAY_TOOLS = ("search_tools", "call_tool")

# Automated turns that run with every tool native. ``eval_run`` is absent on
# purpose: an eval replays a human prompt and must see the human tool list.
_AUTOMATED_TRIGGERS = frozenset({
    "wait", "checkin", "sub_agent", "sub_agent_wave", "sub_agent_message",
})


def is_automated_turn(head_completion) -> bool:
    """Scheduled runs, webhook deliveries, wait wakes, check-ins and sub-agent
    turns. Eval runs count as human turns (see ``_AUTOMATED_TRIGGERS``)."""
    if head_completion is None:
        return False
    source = getattr(head_completion, "trigger_source", None)
    if source and source in _AUTOMATED_TRIGGERS:
        return True
    return bool(
        getattr(head_completion, "scheduled_prompt_id", None)
        or getattr(head_completion, "webhook_id", None)
    )


_ENV_OFF = ("0", "false", "no", "off")
_ENV_ON = ("1", "true", "yes", "on")


def builtin_deferral_enabled(organization_settings=None) -> bool:
    """Whether this organization defers built-in tools at all.

    ``BOW_DEFERRED_TOOLS`` (0/1) decides for the whole server when set, for
    rollback and A/B comparison. Otherwise the org's ``defer_builtin_tools``
    setting decides; it is off by default.
    """
    env = os.environ.get("BOW_DEFERRED_TOOLS", "").strip().lower()
    if env in _ENV_OFF:
        return False
    if env in _ENV_ON:
        return True
    if organization_settings is None:
        return False
    try:
        cfg = organization_settings.get_config("defer_builtin_tools")
    except Exception:
        return False
    return bool(getattr(cfg, "value", cfg) or False)


def deferred_tool_names(
    mode: Optional[str],
    *,
    enabled: bool = True,
    automated: bool = False,
    sub_agent: bool = False,
    app_conversation: bool = False,
) -> FrozenSet[str]:
    """The built-in tool names to defer for a run of this kind.

    ``enabled`` is :func:`builtin_deferral_enabled` for the run's
    organization; False defers nothing (every tool native).
    """
    if not enabled:
        return frozenset()
    if automated or sub_agent or (mode or "chat") in ("subagent", "knowledge"):
        return frozenset()
    names = set(_COMMON)
    if (mode or "chat") == "training":
        names |= _TRAINING
    if app_conversation:
        # An app conversation is about the app: its activity log is the first
        # thing to read when the user says it is broken.
        names.discard("read_artifact_activity")
    return frozenset(names)


def conditional_tool_names(
    mode: Optional[str],
    *,
    enabled: bool = True,
    automated: bool = False,
    sub_agent: bool = False,
    app_conversation: bool = False,
) -> FrozenSet[str]:
    """The tools that are native only once their condition holds.

    Same scope as :func:`deferred_tool_names`. An app conversation is about
    an app that exists, so edit_artifact is always native there.
    """
    if not deferred_tool_names(mode, enabled=enabled, automated=automated,
                               sub_agent=sub_agent, app_conversation=app_conversation):
        return frozenset()
    names = set(CONDITIONAL)
    if app_conversation:
        names.discard("edit_artifact")
    return frozenset(names)


def mark_deferred(catalog: Iterable, names: FrozenSet[str], available: Iterable[str]) -> int:
    """Set ``deferred`` on the catalog's tools named in ``names``.

    ``available`` is the set of tool names the run can call. Deferral needs
    both gateway tools there; otherwise every tool stays native. Returns how
    many tools were deferred.
    """
    catalog = list(catalog or [])
    available = set(available or ())
    enabled = bool(names) and all(g in available for g in GATEWAY_TOOLS)
    count = 0
    for t in catalog:
        flag = enabled and t.name in names
        try:
            t.deferred = flag
        except Exception:
            continue
        count += int(flag)
    return count


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z(`'\"])")
_MAX_SUMMARY = 160


def short_description(description: Optional[str], summary: Optional[str] = None) -> str:
    """One line for a tool: its own ``summary`` when set, else the first
    sentence of its description, capped at ~160 characters on a word."""
    text = (summary or "").strip()
    if not text:
        body = " ".join((description or "").split())
        # Drop a leading "ACTION:" / "RESEARCH:" label some descriptions carry.
        body = re.sub(r"^(ACTION|RESEARCH|READ|WRITE)\s*:\s*", "", body)
        text = _SENTENCE_END.split(body, maxsplit=1)[0] if body else ""
    text = " ".join(text.split())
    if len(text) > _MAX_SUMMARY:
        cut = text[:_MAX_SUMMARY].rsplit(" ", 1)[0].rstrip(",;:—-")
        text = cut + "…"
    return text
