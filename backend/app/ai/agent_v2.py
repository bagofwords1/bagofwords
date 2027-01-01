import asyncio
import json
import logging
import os
import re as _re_mod
import time as _time
import uuid as _uuid_mod
import copy
from collections import Counter
from datetime import datetime
from contextlib import asynccontextmanager, nullcontext
from typing import Any, Dict, List, Optional
from pydantic import ValidationError
from opentelemetry.trace import StatusCode
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import lazyload, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from app.ai.run_errors import run_failure_text
from app.models.report import report_folder_ids
from app.services.conversation_surface import is_app_conversation, is_dashboard_chat
from app.ai import bow_help

from app.data_sources.clients.base import Capability

logger = logging.getLogger(__name__)


from app.ai.llm.reasoning import (
    _detect_thinking_trigger, _effort_to_thinking_config,
    _resolve_reasoning_effort, lower_effort, tool_effort,
)



def hold_batched_reaction(outcomes: list) -> None:
    """A reaction may end the turn only when it was the step's only call.

    Batched with other calls, their results have not been read yet: ending
    there would drop the answer they were fetched for, or leave a ✅ on work
    that failed. The turn goes on and the planner decides with the results."""
    if len(outcomes) < 2:
        return
    for outcome in outcomes:
        observation = outcome.get("observation")
        if outcome.get("tool_name") == "react_to_message" and isinstance(observation, dict):
            observation.pop("analysis_complete", None)


def repeated_call_action(actions: list, threshold: int) -> Optional[str]:
    """Escalation policy for identical successful tool calls in one turn.

    Trailing streak == threshold → 'nudge' (inject a corrective note, turn
    CONTINUES — the model gets one chance to use the result it already has);
    streak > threshold → 'stop' (a genuine loop; end the turn honestly). A
    different call in between resets the streak."""
    if not actions:
        return None
    last = actions[-1]
    streak = 0
    for sig in reversed(actions):
        if sig != last:
            break
        streak += 1
    if streak == threshold:
        return "nudge"
    if streak > threshold:
        return "stop"
    return None


def repeated_call_nudge(tool_name: str) -> str:
    """Corrective note injected on the FIRST repeat — not terminal."""
    return (
        f"NOTE: this {tool_name} call was identical to the previous one and "
        "returned the same result, which is already shown above. Use that "
        "result to continue the task — do not repeat the call. If you need "
        "different data, change the parameters."
    )


# A build ask: a build verb with a page or document noun in the user's message
# (English, Hebrew, Spanish). A how-to question about building is not one.
_BASE_VERBS = r"build|create|make|design|generate|set up|put together|prepare|write|draft"
_HEBREW_VERBS = r"בנה|תבנה|תבני|צור|תיצור|הכן|תכין|כתוב|תכתוב"
_SPANISH_VERBS = r"crea|haz|construye|diseña|prepara|escribe|redacta"
_BUILD_VERB_SRC = (
    r"(\b(" + _BASE_VERBS + r")\b|\bturn\b.*\binto\b"
    r"|" + _HEBREW_VERBS + r"|\b(" + _SPANISH_VERBS + r")\b)"
)
_PAGE_NOUN = _re_mod.compile(
    r"(?i)(\b(dashboards?|scorecards?|pages?|apps?|artifacts?|portals?|screens?|forms?|trackers?|explorers?|calculators?|tableros?|panel|página|pantalla|aplicación)\b"
    r"|דשבורד|לוח מחוונים|לוח בקרה|דף|עמוד|אפליקציה|פורטל|מסך)"
)
_DOC_NOUN = _re_mod.compile(
    r"(?i)(\b(reports?|documents?|docs?|summary|summaries|reviews?|memos?|briefs?|write-?ups?|informes?|reportes?|resumen|documento)\b"
    r"|דוח|דו\"ח|מסמך|סיכום|תקציר)"
)
_HOW_TO = _re_mod.compile(r"(?i)^\s*(how (do|can|should) i|how to|can you (explain|tell)|what is|why|איך|מה זה|למה|cómo|qué es|por qué)\b")

# Negation scope. A negation word, then at most a few filler words ("don't
# even bother to", "no me") or a short aside between commas ("do not, under
# any circumstances, build"), then the next word: that word is what is negated.
# A negated build verb takes its clause with it ("don't make a page, write a
# report" leaves the report); a noun after "without"/"no need for"/"instead of"
# is negated alone ("a report without a dashboard"), and "or" carries that on
# to the next noun ("without a dashboard or a report"). A negation aimed at
# anything else ("build a dashboard, don't include refunds") leaves the ask
# standing, and so does a bare "no" before the verb ("no, build the dashboard").
_NEGATION = (
    r"(?:\b(?:don'?t|do not|does not|doesn'?t|never|not|needn'?t|shouldn'?t|should not|without|nunca|sin"
    r"|no need (?:to|for)|no hace falta|no es necesario)\b"
    r"|(?<![\u0590-\u05FF])(?:אל|לא|בלי|ללא|אין צורך)(?![\u0590-\u05FF]))"
)
# The aside follows only a negation that cannot stand alone as "no": "לא, כמו
# שאמרתי, תבנה דשבורד" and "if not, as discussed, build a dashboard" are asks.
_NEGATION_ASIDE = (
    r"(?:(?:(?<=\bdon't)|(?<=\bdont)|(?<=\bdo not)|(?<=\bnever)|(?<=\bshouldn't)|(?<=\bshouldnt)|(?<=\bshould not)|(?<=אל))"
    r"\s*,[^,.;:!?\n]{1,40},)?"
)
_NEGATION_FILLER = (
    r"(?:(?:just|only|simply|even|ever|need|needs|have|bother|please|you|to|want|wanna|going|gonna|i|we|actually|really|"
    r"me|nos|le|lo|que|crear|hacer|צריך|צריכה|צריכים|רוצה|ל)\s+){0,3}"
)
_INSTEAD_OF = r"(?:\b(?:instead of|rather than|en lugar de|en vez de)\b|(?<![\u0590-\u05FF])במקום(?![\u0590-\u05FF]))"
# Forms a build verb takes only under a negation or "instead of": the Spanish
# negative imperative and infinitive ("no hagas", "sin crear"), the English
# gerund ("without building") and the Hebrew infinitive ("לא ליצור").
_GERUNDS = r"building|creating|making|designing|generating|setting up|putting together|preparing|writing|drafting"
_SPANISH_INFINITIVES = r"crear|hacer|construir|diseñar|preparar|escribir|redactar|generar"
_HEBREW_INFINITIVES = r"לבנות|ליצור|להכין|לעשות|לכתוב"
_SPANISH_NEGATED_VERB = (
    r"\b(?:crees|hagas|construyas|diseñes|prepares|escribas|redactes|generes|" + _SPANISH_INFINITIVES + r")\b"
)
_DEPENDENT_VERB = (
    r"(?:\b(?:" + _GERUNDS + r")\b|" + _SPANISH_NEGATED_VERB + r"|תעשה|תעשי|" + _HEBREW_INFINITIVES + r")"
)
_NEGATED_VERB = _re_mod.compile(
    r"(?i)(?:" + _NEGATION + _NEGATION_ASIDE + r"\s+" + _NEGATION_FILLER + r"(?:" + _BUILD_VERB_SRC + r"|" + _DEPENDENT_VERB + r")"
    # Spanish "no" negates the verb form that only follows it; English "no" does not ("no, build it").
    r"|\bno\s+(?:(?:me|nos|te|le|lo|la|que|quiero|necesito)\s+){0,2}" + _SPANISH_NEGATED_VERB
    + r"|" + _INSTEAD_OF + r"\s+" + _DEPENDENT_VERB + r")"
)
_ARTICLE = r"(?:(?:a|an|the|any|el|la|los|las|un|una|ningún|ninguna)\s+)?"
# A noun is negated by "without", "no", "no need for", "don't need", "instead
# of"… right before it, or by one of those before an earlier noun it is joined
# to with "or" ("no dashboard or report").
_NEGATED_NOUN_TAIL = _re_mod.compile(
    r"(?i)(?:\b(?:without|no|not|neither|nor|sin|ni)\b|\bno need for\b|\b(?:don'?t|do not) (?:need|want)\b"
    r"|\b(?:instead of|rather than|en lugar de|en vez de)\b"
    r"|\bno hace falta\b|\bno (?:necesito|quiero)\b"
    r"|(?<![\u0590-\u05FF])(?:בלי|ללא|אין צורך|לא צריך|לא רוצה|במקום)(?![\u0590-\u05FF]))"
    r"\s*" + _ARTICLE + r"(?:[\w-]+\s+)?"
    r"(?:[\w\"-]+\s+(?:or|o|או)\s+" + _ARTICLE + r"(?:[\w-]+\s+)?){0,2}"
    r"[בהל]?$"
)
_CLAUSE_END = _re_mod.compile(r"[.,;:!?\n]|\b(?:but|instead|pero|sino)\b|אבל|במקום")
# A negated gerund or infinitive ("instead of writing a long answer build a
# dashboard", "לא רוצה לכתוב שאילתות אז תבנה דשבורד") also ends at the next
# imperative build verb, or at Hebrew "אז": that verb opens the ask itself.
_GERUND_OR_INFINITIVE = tuple("|".join((_GERUNDS, _SPANISH_INFINITIVES, _HEBREW_INFINITIVES)).split("|"))
_DEPENDENT_END = _re_mod.compile(
    _CLAUSE_END.pattern + r"|(?i:\b(?:" + _BASE_VERBS + r"|" + _SPANISH_VERBS + r")\b)"
    r"|(?<![\u0590-\u05FF])(?:" + _HEBREW_VERBS + r"|אז)(?![\u0590-\u05FF])"
)
# An explicit ask for the answer in chat or in text, unless it is itself
# negated ("don't just answer in chat", "not a text-only answer"). These
# phrases name the place, so they decide wherever they stand.
_CHAT_ONLY = _re_mod.compile(
    r"(?i)(\b(?:(?:answer|reply|respond)\s+(?:it\s+)?(?:only\s+)?in (?:the )?chat"
    r"|(?:in\s+)?(?:plain\s+)?text[- ]only|chat[- ]only"
    r"|(?:responde|contesta)\s+(?:solo\s+)?en el chat|solo en el chat|solo (?:en )?texto)\b"
    r"|(?:ת)?ענה\s+(?:רק\s+)?בצ'?אט|רק\s+בצ'?אט|בצ'?אט\s+בלבד|בטקסט\s+בלבד)"
)
# "just answer", "only tell me", "reply here" name no place. They decide only
# when no build ask comes before them: "just answer, I'll build the dashboard
# myself" is a chat ask, "build it and just tell me when it is ready" is not.
# One scan finds both: these phrases up to the first build verb that stands.
_SOFT_CHAT_ONLY_OR_VERB = _re_mod.compile(
    r"(?i)\b(?:(?P<soft>(?<!-)(?:(?:just|only|simply)\s+(?:answer|reply|respond|tell me)\b"
    r"|(?:answer|reply|respond)\s+(?:it\s+)?here\b"
    r"|solo\s+(?:responde|contesta|dime)\b|responde\s+(?:solo\s+)?aquí\b))"
    r"|(?:" + _BASE_VERBS + r"|" + _SPANISH_VERBS + r")\b|turn\b.*\binto\b)"
    r"|(?P<soft_he>רק\s+(?:(?:ת)?ענה|תשובה))|" + _HEBREW_VERBS
)
_NEGATED_TAIL = _re_mod.compile(
    r"(?i)(?:" + _NEGATION + r"|\bno\b)\s+" + _NEGATION_FILLER + r"(?:(?:a|an|the|un|una)\s+)?$"
)


def _negated_spans(text: str) -> list:
    """(start, end) of each negated build verb through the end of its clause,
    in order, with overlapping spans joined."""
    spans = []
    stops = {}  # per stop pattern, the last stop found: it also ends every later span that starts before it
    for m in _NEGATED_VERB.finditer(text):
        end = _DEPENDENT_END if m.group(0).lower().endswith(_GERUND_OR_INFINITIVE) else _CLAUSE_END
        if stops.get(end, -1) < m.end():
            stop = end.search(text, m.end())
            stops[end] = stop.start() if stop else len(text)
        if spans and m.start() < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], stops[end]))
        else:
            spans.append((m.start(), stops[end]))
    return spans


def _negated(text: str, at: int) -> bool:
    return bool(_NEGATED_TAIL.search(text[max(0, at - 40):at]))


def _next_verb(scan, soft_at: list):
    """Start of the next build verb in ``scan``; the soft chat-only phrases
    passed on the way are added to ``soft_at``."""
    for m in scan:
        if m.lastgroup is None:
            return m.start()
        soft_at.append(m.start())
    return None


def _span_at(spans: list, i: int, at: int) -> int:
    """Index of the first span, from ``i`` on, that ends after ``at``. ``at``
    lies in a negated span when that one starts at or before it."""
    while i < len(spans) and spans[i][1] <= at:
        i += 1
    return i


def _live_noun(pattern, text: str, spans: list) -> bool:
    """True when a noun lies outside every negated span and is not itself
    negated ("without a dashboard")."""
    i = 0
    for m in pattern.finditer(text):
        at = m.start()
        i = _span_at(spans, i, at)
        if (i == len(spans) or spans[i][0] > at) and not _NEGATED_NOUN_TAIL.search(text[max(0, at - 60):at]):
            return True
    return False


def build_ask_kinds(message: str) -> set:
    """{"page"} / {"doc"} / both when the user's message asks to build one; empty otherwise.

    A how-to question, an explicit chat-only ask ("answer in chat", "text
    only", "רק בצ'אט", "solo en el chat"), a "just answer" / "רק תענה" / "solo
    responde" with no build verb before it, and a build that is itself negated
    ("don't create a dashboard", "אל תבנה דשבורד", "no hagas un tablero",
    "sin dashboard") are not.
    """
    text = str(message or "")
    if not text.strip() or _HOW_TO.search(text):
        return set()
    scan, soft_at = _SOFT_CHAT_ONLY_OR_VERB.finditer(text), []
    verb = _next_verb(scan, soft_at)
    if verb is None or any(not _negated(text, m.start()) for m in _CHAT_ONLY.finditer(text)):
        return set()
    spans = _negated_spans(text)
    i = 0
    while verb is not None:  # on to the first build verb outside every negated span
        i = _span_at(spans, i, verb)
        if i == len(spans) or spans[i][0] > verb:
            break
        verb = _next_verb(scan, soft_at)
    if verb is None or any(not _negated(text, at) for at in soft_at):
        return set()
    return {kind for kind, noun in (("page", _PAGE_NOUN), ("doc", _DOC_NOUN)) if _live_noun(noun, text, spans)}


def forced_build_note(kinds: set) -> str:
    """The observation for the one forced call a turn gets when it tried to end without the build."""
    what = "a page" if kinds == {"page"} else "a document" if kinds == {"doc"} else "a page or a document"
    return (
        f"The user asked for {what}, and this turn was about to end without building it. "
        "Build it now from the data you already have: call create_artifact for a page or create_doc for a "
        "document, and state any limits or doubts about the data on it. If something truly blocks the build "
        "(the data can't answer the ask), call clarify and ask the user how to proceed. A text-only answer is "
        "not available for this step."
    )


def repeated_call_final_answer(tool_name: str, times: int) -> str:
    """Message injected when the repeated-identical-call breaker fires.

    It must NOT claim success — the breaker fires precisely because the model
    kept re-issuing a call whose result it (apparently) couldn't use, which
    historically meant the result never reached it. Point at the existing
    result instead of fabricating an achievement."""
    return (
        f"Stopping: the {tool_name} tool was called {times} times with identical "
        "parameters. Its result was already returned above — use that result "
        "directly, or call the tool again with different parameters. Do not "
        "repeat the same call."
    )


# Consecutive failed saves to one list before the agent is told to stop
# retrying, and before the turn is ended. A fix-and-retry usually lands on the
# first or second retry; a run seen live looped on one error for 30+ minutes.
LIST_SAVE_WARN_AT = 3
LIST_SAVE_STOP_AT = 5


def list_save_failure_action(streaks: dict, list_id, failed: bool) -> Optional[str]:
    """Per-list streak of failed submit_list calls in this run.

    Returns 'warn' on the LIST_SAVE_WARN_AT-th consecutive failure, 'stop' from
    LIST_SAVE_STOP_AT on, else None. A successful save to the list resets it;
    lists are counted independently."""
    key = str(list_id or "")
    if not failed:
        streaks.pop(key, None)
        return None
    n = streaks.get(key, 0) + 1
    streaks[key] = n
    if n >= LIST_SAVE_STOP_AT:
        return "stop"
    if n == LIST_SAVE_WARN_AT:
        return "warn"
    return None


def list_save_failure_note(times: int) -> str:
    return (
        f"NOTE: saving to this list has now failed {times} times in a row. Read the errors above "
        "and fix exactly those fields, sending every record in full. If you cannot fix them, stop "
        "saving and tell the user which records or fields are blocking and why."
    )


def list_save_failure_final_answer(list_name, errors) -> str:
    name = f"'{list_name}'" if list_name else "the list"
    last = "; ".join(str(e) for e in (errors or [])[:3])
    return (
        f"Stopping: saving to {name} failed {LIST_SAVE_STOP_AT} times in a row, so nothing more was "
        "saved in this step. Rows saved earlier are kept."
        + (f" Last error: {last}." if last else "")
        + " Tell me how to proceed, or ask me to retry with fewer records."
    )


# Consecutive failed dashboard builds (create_artifact / edit_artifact) in one
# turn before the agent is told to change approach, and before the turn is
# ended. Each attempt is a full code generation plus a render; a run seen live
# made 15 in a row on one mistake (about 900k tokens) and was still going.
ARTIFACT_BUILD_WARN_AT = 2
ARTIFACT_BUILD_STOP_AT = 4
ARTIFACT_BUILD_TOOLS = frozenset({"create_artifact", "edit_artifact"})


def artifact_build_failure_action(streak: dict, failed: bool) -> Optional[str]:
    """Streak of failed dashboard builds in this run.

    Returns 'warn' on the ARTIFACT_BUILD_WARN_AT-th consecutive failure, 'stop'
    from ARTIFACT_BUILD_STOP_AT on, else None. Any successful build resets it.
    create_artifact and edit_artifact share the streak: switching tool is not a
    new approach."""
    if not failed:
        streak["n"] = 0
        return None
    n = streak.get("n", 0) + 1
    streak["n"] = n
    if n >= ARTIFACT_BUILD_STOP_AT:
        return "stop"
    if n == ARTIFACT_BUILD_WARN_AT:
        return "warn"
    return None


def artifact_build_failure_note(times: int) -> str:
    return (
        f"NOTE: building this dashboard has now failed {times} times in a row. Do not resubmit the "
        "same code with small variations. Read the error and its remediation above and change exactly "
        f"that; if you cannot, write a much simpler page. After {ARTIFACT_BUILD_STOP_AT} consecutive "
        "failures the turn ends."
    )


def artifact_build_failure_final_answer(last_error) -> str:
    detail = str(last_error or "").strip().replace("\n", " ")[:300]
    return (
        f"I could not build the dashboard: it failed {ARTIFACT_BUILD_STOP_AT} times in a row, so I stopped "
        "retrying. Nothing was saved."
        + (f" Last error: {detail}" if detail else "")
        + " You can ask me to try again, or to build a simpler version."
    )


def _issued_args(arguments) -> dict:
    """A tool call's arguments as the model issued them, minus server-side
    annotations (``_progress`` and friends are added after the call)."""
    if not isinstance(arguments, dict):
        return {}
    return {k: v for k, v in arguments.items() if not str(k).startswith("_")}


def nativize_replayed_calls(turns, list_routing: dict, mcp_routing: dict, native_names=None) -> int:
    """Point rehydrated gateway calls back at the tool the model has.

    Durable history is rebuilt from ToolExecution rows, which store the
    gateway call (``submit_list``/``execute_mcp``). Replayed under that name
    the model sees a tool it does not have, so it does not recognise its own
    earlier save. An MCP tool in ``native_names`` replays under its native
    name; one past tools_max (routed, not native) replays as the
    ``call_tool`` call that reaches it, since its native name is not in the
    tool list. ``native_names=None`` treats every routed tool as native.
    Returns the number of calls remapped.
    """
    by_list = {r["list_id"]: name for name, r in (list_routing or {}).items()}
    by_mcp = {(r.get("connection_id"), r.get("tool_name")): name for name, r in (mcp_routing or {}).items()}
    native = set(by_mcp.values()) if native_names is None else set(native_names)
    n = 0
    for turn in turns:
        for p in turn.parts:
            if not isinstance(p, ToolCallPart) or p.replay_name or not isinstance(p.args, dict):
                continue
            if p.tool_name == "submit_list" and p.args.get("list_id") in by_list:
                p.replay_name = by_list[p.args["list_id"]]
                p.replay_args = {"records": p.args.get("records") or []}
            elif p.tool_name == "execute_mcp" and (p.args.get("connection_id"), p.args.get("tool_name")) in by_mcp:
                name = by_mcp[(p.args["connection_id"], p.args["tool_name"])]
                inner = p.args.get("arguments")
                inner = dict(inner) if isinstance(inner, dict) else {}
                if name in native:
                    p.replay_name, p.replay_args = name, inner
                else:
                    p.replay_name, p.replay_args = "call_tool", {"name": name, "arguments": inner}
            else:
                continue
            n += 1
    return n


# Capabilities a connector client may declare that gate a tool in the
# catalog. Browser is excluded: browser tools have their own live eligibility
# check (_refresh_browser_tool_catalog) and are never capability candidates.
CONNECTOR_CAPABILITIES = frozenset(
    c.value for c in Capability if c not in (Capability.QUERY, Capability.BROWSER)
)


def capabilities_for_agents(agents) -> set:
    """Capability names the agents' connections declare (client class level).

    A connection whose client cannot be resolved contributes nothing; it never
    hides the capabilities of the others.
    """
    from app.schemas.data_source_registry import resolve_client_class

    caps: set = set()
    for ds in agents or []:
        try:
            connections = list(getattr(ds, "connections", None) or [])
        except Exception:  # unloaded relationship outside a greenlet, detached row
            logger.warning("capabilities: connections unavailable for agent %r",
                           getattr(ds, "id", None), exc_info=True)
            continue
        for conn in connections:
            try:
                cls = resolve_client_class(conn.type)
            except Exception:
                logger.warning("capabilities: no client class for connection type %r",
                               getattr(conn, "type", None), exc_info=True)
                continue
            config_caps = getattr(cls, "capabilities_for_config", None)
            declared = config_caps(getattr(conn, "config", None)) if config_caps else getattr(cls, "capabilities", set())
            for cap in declared or set():
                caps.add(getattr(cap, "value", str(cap)))
    return caps


def capabilities_for_report_files(has_files: bool) -> set:
    """Capabilities the report's OWN file space contributes to the tool
    catalog. Session files (uploads, plus the run agents' library files)
    back read_file (lazy content/pages/vision) and grep_files (line sweep)
    even with no file connector attached; discovery stays with the <files>
    index, so list/search remain connector-only."""
    return {"read_file", "grep_files"} if has_files else set()


# Bookkeeping tools: write-only working-memory upkeep whose observations carry
# nothing the planner needs next turn (an ack + an id). They render as one-line
# acks inside a batch aggregate, and a bookkeeping-only step must never evict
# the previous substantive observation (see _carry_substantive_observation).
_BOOKKEEPING_TOOLS = frozenset({"create_note", "edit_note", "create_memory", "edit_memory"})
MEMORY_TOOL_NAMES = frozenset({"create_memory", "edit_memory", "search_memory"})


def _observation_failed(observation) -> bool:
    """True when a tool observation signals failure.

    Tools report failure in two ways: a truthy ``error`` payload, or an explicit
    ``success: False`` with no ``error`` key (e.g. execute_mcp on a tool-level
    MCP error). Checking only ``error`` mislabels the latter as success, which is
    why failed MCP calls used to show a green ✓ in the trace. Treat either as a
    failure.
    """
    if not observation:
        return False
    if observation.get("error"):
        return True
    if observation.get("success") is False:
        return True
    return False


def _observation_error_message(observation) -> Optional[str]:
    """Best-effort human-readable error string from a failed observation.

    Handles both the structured ``error: {message: ...}`` shape and the flatter
    ``success: False`` + ``summary`` shape that execute_mcp and friends emit.
    """
    if not observation:
        return None
    err = observation.get("error")
    if isinstance(err, dict):
        return err.get("message") or None
    if isinstance(err, str) and err.strip():
        return err
    if observation.get("success") is False:
        return observation.get("error_message") or observation.get("summary") or None
    return None


# Tools whose invocations may overlap when the planner emits several tool
# calls in one decision. Everything else forces the batch back to serial:
# tools outside this set haven't been audited for concurrent side-effects
# (shared clients, artifact state, email sends, ...).
_PARALLEL_SAFE_TOOLS = frozenset({"inspect_data", "create_data"})

# Per-action watchdog (see AgentV2._run_action_with_timeout). The ToolRunner's
# hard timeout bounds the tool itself; this bounds the WHOLE action: the
# barrier before it, the database lock and writes around the tool, and the
# hand-off that attaches the tool's row to its block. Without it, one action
# that never returns leaves its "Planning (action)" block in_progress with no
# tool, and the run waits for it until someone stops it by hand.
#
# The budget is the tool's own hard limit plus this margin for the work around
# it, so a tool that is merely slow is always caught by the ToolRunner first
# (with its own, more specific error). BOW_AGENT_ACTION_TIMEOUT_S overrides
# the computed budget for every tool; 0 turns the watchdog off.
_ACTION_TIMEOUT_MARGIN_S = 180
# After cancelling a stuck action, how long to wait for it to unwind.
_ACTION_CANCEL_GRACE_S = 10.0
# Bounds the fresh-session writes that close a timed-out action's rows.
_ACTION_CLOSE_WRITE_TIMEOUT_S = 15.0
# From this many timed-out actions in one run, the planner is told to stop
# calling tools and finish (a skipped action never reaches the failure
# breakers, so nothing else would stop a retry loop on a step that hangs).
_ACTION_TIMEOUTS_BEFORE_GIVING_UP = 2

# Where an action is, for the timeout message. Set by the dispatcher and by
# _run_one as the action moves on (ToolInvocationState.stage).
_ACTION_STAGE_LABELS = {
    "starting": "starting the step",
    "waiting_for_charts": "waiting for the charts of earlier steps to be saved",
    "checking_call": "checking the tool call before running it",
    "waiting_db_lock_to_start": "waiting for the database lock to record the tool's start",
    "recording_start": "recording the tool's start in the database",
    "preparing_context": "preparing the context for the tool",
    "waiting_db_lock_before_run": "waiting for the database lock before running the tool",
    "running_tool": "running the tool",
    "saving_output": "saving the tool's output (queries, steps, charts)",
    "waiting_db_lock_to_finish": "waiting for the database lock to record the tool's result",
    "recording_result": "recording the tool's result and attaching it to the step",
    "finishing": "finishing up after the tool",
}


def _action_stage_label(stage: Optional[str]) -> str:
    return _ACTION_STAGE_LABELS.get(stage or "", stage or "an unknown stage")


def _set_action_stage(inv, stage: str) -> None:
    """Record where an action is. Only a real ToolInvocationState carries a
    stage; the legacy _AgentStateProxy would write it onto the agent."""
    if isinstance(inv, ToolInvocationState):
        inv.stage = stage


def _format_duration(seconds: float) -> str:
    if seconds < 10:
        return f"{seconds:g} seconds"
    seconds = int(round(seconds))
    if seconds < 120:
        return f"{seconds} seconds"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} minutes" if not rest else f"{minutes} min {rest} s"


def _await_chain(task: "asyncio.Task", limit: int = 40) -> list:
    """Where a suspended task is waiting, outermost first: one
    ``path:line in function`` per coroutine in its await chain, ending with
    what the innermost one awaits (a Future, a lock's waiter). Unlike
    ``task.get_stack()``, which returns only the task's own frame, this
    follows ``cr_await`` down to the call that is actually blocked."""
    chain: list = []
    obj = task.get_coro() if hasattr(task, "get_coro") else None
    while obj is not None and len(chain) < limit:
        frame = (getattr(obj, "cr_frame", None) or getattr(obj, "gi_frame", None)
                 or getattr(obj, "ag_frame", None))
        if frame is None:
            chain.append(f"<awaiting {type(obj).__name__}>")
            break
        path = frame.f_code.co_filename
        for marker in ("/backend/", "/site-packages/", "/lib/python"):
            if marker in path:
                path = path.split(marker, 1)[1]
                if marker == "/lib/python":  # "3.13/asyncio/locks.py" -> "asyncio/locks.py"
                    path = path.split("/", 1)[-1]
                break
        chain.append(f"{path}:{frame.f_lineno} in {frame.f_code.co_name}")
        obj = (getattr(obj, "cr_await", None) or getattr(obj, "gi_yieldfrom", None)
               or getattr(obj, "ag_await", None))
    return chain

# Tools that start a fresh created-objects scope: each invocation gets an
# empty ToolInvocationState instead of inheriting the previous tool's
# query/step/visualization (mirrors the old per-action self.current_* reset).
# write_csv belongs here too: it produces its own Step/Query/Visualization via
# the data_model_type_determined event. Without a fresh scope it inherits the
# previous data tool's step, the step-creation guard (`not cur_step`) skips, and
# every write_csv in a session renders the same stale widget preview.
_INVOCATION_RESET_TOOLS = frozenset({"create_widget", "create_data", "describe_entity", "write_csv"})


def _name_query(tool_name: str, observation, step_id, query) -> None:
    """Give a data tool's result the id of the query it saved. The short form
    of a result keeps its ids, and ``read_query`` opens it by this one: with
    only the step's id there, the agent tried that one first and got nothing."""
    if tool_name not in _INVOCATION_RESET_TOOLS or not step_id or query is None:
        return
    if isinstance(observation, dict) and not observation.get("query_id"):
        observation["query_id"] = str(query.id)


def resolve_created_step_id(tool_name: str, observation, current_step_id) -> Optional[str]:
    """The Step a finished tool created, for its tool_executions row.

    A tool that reports its step (``step_id`` in the observation) wins. The
    invocation's current step is only a fallback for the tools that create
    their step through progress events — the invocation-reset data tools.
    Every other tool (create_artifact, edit_artifact, generate_image, ...)
    created no step: stamping the invocation's last chart on it made chat
    channels send that chart again as the tool's output, in place of a
    dashboard link or a generated picture.
    """
    if isinstance(observation, dict) and observation.get("step_id"):
        return observation["step_id"]
    if tool_name in _INVOCATION_RESET_TOOLS and current_step_id:
        return current_step_id
    return None

# How long a tool-supplied image (a rendered page, a screenshot, a picture
# read with read_file) stays attached as a vision block on the legacy
# (non-transcript) channel.
#
# It used to be exactly one iteration: the image was extracted from the
# observation and deleted, so the turn AFTER the read was the only turn that
# could see it. A task needing the picture *and* something else — "does the
# screenshot match what this query returns?" — could then never hold both at
# once. Now the newest MAX_RETAINED_IMAGES stay, whole steps at a time, newest
# first — the same rule the native transcript applies to its tool results (see
# transcript.retained_prefix), so both paths keep the same pictures.
from app.ai.context.transcript import (  # noqa: E402
    MAX_RETAINED_IMAGES as _MAX_RETAINED_IMAGES,  # noqa: F401 - imported from here by tests/unit/test_vision_image_retention.py
    retained_prefix as _retained_prefix,
)


def _agent_image_limit(agent) -> Optional[int]:
    """Most images the agent's current model accepts per request (admin
    setting or learned from the endpoint); None = no extra limit."""
    from app.ai.llm.image_limit import effective_image_limit
    return effective_image_limit(getattr(agent, "model", None))


def _cap_legacy_images(recent: list, planner_input, user: list, tools: list, limit: int) -> tuple:
    """Bound the legacy side channel to ``limit`` images (see
    transcript.image_cap_plan): user images first, then tool images by whole
    step, newest first. ``recent`` is the agent's step record
    (``_recent_vision_images``). Notes the omission on the last observation so
    the model knows a picture was there."""
    from app.ai.context.transcript import image_cap_plan
    from app.ai.llm.image_limit import omitted_image_marker

    steps = [list(e.get("images") or []) for e in recent]
    if sum(len(s) for s in steps) != len(tools):
        steps = [[img] for img in tools]  # not from the step record: one unit each
    newest_first = list(reversed(steps))
    user_kept, plan = image_cap_plan(len(user), [len(s) for s in newest_first], limit, protected=0)
    kept_tools = [img for step, keep in reversed(list(zip(newest_first, plan))) for img in step[:keep]]
    kept_user = user[len(user) - user_kept:] if user_kept else []
    omitted = len(user) + len(tools) - len(kept_user) - len(kept_tools)
    observation = getattr(planner_input, "last_observation", None)
    if omitted and isinstance(observation, dict):
        observation["images_omitted"] = f"{omitted} x {omitted_image_marker(limit)}"
    return kept_user, kept_tools




# Numeric split of a tool's duration for the live chat (codegen, its reasoning,
# execution). Per-query entries are left out: they carry SQL text, which the
# REST serializer redacts by code visibility and a live event must not leak.
_TIMING_SPLIT_KEYS = ("codegen_ms", "codegen_reasoning_ms", "execution_ms")


def _timing_split(tool_execution):
    timings = getattr(tool_execution, "sub_timings_json", None)
    if not isinstance(timings, dict):
        return None
    split = {k: timings[k] for k in _TIMING_SPLIT_KEYS if timings.get(k) is not None}
    return split or None

class ToolInvocationState:
    """Created-object state for one tool invocation.

    Replaces the agent-instance-wide ``self.current_query/step/...`` fields
    for the duration of a tool call so concurrent invocations can't
    cross-attribute each other's created queries/steps/visualizations. The
    agent adopts the last invocation's state after each batch (in action
    order) to preserve the legacy "current = latest created" semantics for
    the next loop iteration.
    """

    __slots__ = (
        "current_query",
        "current_step",
        "current_step_id",
        "current_visualization",
        "current_widget",
        # Where the invocation is (a key of _ACTION_STAGE_LABELS): read by
        # the per-action timeout to say where a stuck action stopped.
        "stage",
        # Loop time at which the action itself began, after the barrier that
        # waits for earlier charts: the tool's budget counts from here.
        "run_started_at",
    )

    def __init__(self, *, query=None, step=None, step_id=None, visualization=None, widget=None):
        self.current_query = query
        self.current_step = step
        self.current_step_id = step_id
        self.current_visualization = visualization
        self.current_widget = widget
        self.stage = "starting"
        self.run_started_at = None


class _AgentStateProxy:
    """Adapter exposing the agent's legacy ``self.current_*`` fields through
    the ToolInvocationState attribute interface. Used by call sites that
    predate per-invocation state (e.g. the knowledge-harness tool loop) so
    reads/writes keep landing on the agent instance."""

    __slots__ = ("_agent",)

    def __init__(self, agent):
        object.__setattr__(self, "_agent", agent)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_agent"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_agent"), name, value)


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        val = int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        val = default
    return max(lo, min(hi, val))


# --- Test-only fault injection (sandbox verification) -----------------------
# BOW_AGENT_LOOP_FAULTS arms N simulated crashes inside the agent loop, raised
# at the top of an iteration once loop_index >= BOW_AGENT_LOOP_FAULT_MIN_INDEX
# (default 1 — i.e. mid-run, after at least one planner/tool step completed).
# Used by the sandbox feedback loop to verify the loop-level rescue
# (retry -> LLM fallback) end-to-end. Defaults to 0 = inert in any real
# deployment; the budget is process-wide and burns down to zero.
_LOOP_FAULT_BUDGET = _env_int("BOW_AGENT_LOOP_FAULTS", 0, 0, 100)
_LOOP_FAULT_MIN_INDEX = _env_int("BOW_AGENT_LOOP_FAULT_MIN_INDEX", 1, 0, 100)
# "runtime" (default) raises a generic RuntimeError; "context" raises an
# Anthropic-shaped context_length rejection so the overflow remediation
# (shrinking trim budget, forced compaction, window-aware fallback) is
# exercisable end-to-end without actually building a 200k-token prompt.
_LOOP_FAULT_KIND = os.environ.get("BOW_AGENT_LOOP_FAULT_KIND", "runtime")


def _maybe_inject_loop_fault(loop_index: int) -> None:
    global _LOOP_FAULT_BUDGET
    if _LOOP_FAULT_BUDGET > 0 and loop_index >= _LOOP_FAULT_MIN_INDEX:
        _LOOP_FAULT_BUDGET -= 1
        if _LOOP_FAULT_KIND == "context":
            raise RuntimeError(
                "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
                "'message': 'prompt is too long: 250000 tokens > 200000 maximum'}} "
                f"[fault-injection loop_index={loop_index}, {_LOOP_FAULT_BUDGET} fault(s) remaining]"
            )
        raise RuntimeError(
            f"[fault-injection] simulated agent loop crash at loop_index={loop_index} "
            f"({_LOOP_FAULT_BUDGET} fault(s) remaining)"
        )


# Matches the actual-vs-limit numbers providers put in context-length
# rejections. Operand order differs per provider, so each pattern declares
# which group is the actual count and which is the limit:
#   - Anthropic (also passed through by Bedrock Claude):
#       "prompt is too long: 250000 tokens > 200000 maximum"      (actual, limit)
#   - OpenAI / Azure / vLLM-compatible:
#       "maximum context length is 128000 tokens. However, your
#        messages resulted in 130000 tokens" / "you requested …"  (limit, actual)
#   - Gemini:
#       "The input token count (1200000) exceeds the maximum
#        number of tokens allowed (1048576)"                      (actual, limit)
_CONTEXT_OVERFLOW_PATTERNS = (
    (_re_mod.compile(r"(\d[\d,]*)\s*tokens?\s*>\s*(\d[\d,]*)"), 1, 2),
    (_re_mod.compile(
        r"maximum context length is\s+(\d[\d,]*)\s+tokens?.{0,200}?(?:resulted in|requested)\s+(\d[\d,]*)",
        _re_mod.IGNORECASE | _re_mod.DOTALL,
    ), 2, 1),
    (_re_mod.compile(
        r"input token count\s*\((\d[\d,]*)\)\s*exceeds the maximum number of tokens allowed\s*\((\d[\d,]*)\)",
        _re_mod.IGNORECASE,
    ), 1, 2),
    # OpenAI Chat Completions (current wording, observed on gpt-6-luna):
    #   "Input tokens exceed the configured limit of 922000 tokens. Your
    #    messages resulted in 1200007 tokens."                  (limit, actual)
    # The Responses API says only "Your input exceeds the context window of
    # this model" — no numbers, so it takes the geometric fallback.
    (_re_mod.compile(
        r"configured limit of\s+(\d[\d,]*)\s+tokens?.{0,200}?resulted in\s+(\d[\d,]*)",
        _re_mod.IGNORECASE | _re_mod.DOTALL,
    ), 2, 1),
)


# Synchronous folds an overflow may force in one run.
MAX_OVERFLOW_COMPACTIONS = 3


# Classified LLM error codes for which re-running the planner on the same model
# cannot help: the identical prompt is rejected identically every time.
_PLANNER_NO_RETRY_CODES = ("content_filter", "pii_blocked")


def _planner_retry_is_pointless(llm_err_payload: Optional[dict]) -> bool:
    """True when a planner LLM error must end the turn instead of retrying.

    A provider content filter (e.g. Azure Prompt Shields flagging the prompt as
    a jailbreak) blocks the same request on every attempt; retrying
    only delays the error and hides its cause behind a generic retry notice.
    A PII block is the same kind of refusal: the org's policy for this provider
    would refuse the identical prompt again, and it is never fallback-eligible
    (another provider must not receive what this one's policy refused).
    """
    return bool(llm_err_payload) and llm_err_payload.get("code") in _PLANNER_NO_RETRY_CODES


def _shrunk_context_factor(current: float, provider_message: Optional[str]) -> float:
    """Next trim-budget factor after a context_length rejection.

    A blind retry of a context overflow is deterministic: same inputs, same
    (under)estimate in trim_context_to_budget, same oversized prompt. Prefer
    the provider's own numbers so one retry lands under the real limit (their
    ratio × 0.95 margin); fall back to a 0.85 geometric decay when the message
    carries none. A parsed ratio that wouldn't shrink below ``current`` decays
    instead — progress every attempt. Floor 0.2: below that the input is
    broken some other way and trimming harder won't save it.
    """
    exact = None
    try:
        for _pat, _actual_g, _limit_g in _CONTEXT_OVERFLOW_PATTERNS:
            m = _pat.search(provider_message or "")
            if not m:
                continue
            actual = int(m.group(_actual_g).replace(",", ""))
            limit = int(m.group(_limit_g).replace(",", ""))
            if actual > limit > 0:
                exact = (limit / actual) * 0.95
            break
    except Exception:
        exact = None
    if exact is not None and exact < current:
        nxt = exact
    else:
        nxt = current * 0.85
    return max(0.2, nxt)


from app.ai.code_execution.code_execution import ml_training_settings
from app.ai.agents.planner import PlannerV3
from app.ai.agents.notes_context import build_notes_context
from app.ai.run_control import (
    ApproachFailureTracker,
    apply_failure_strategy_policy,
    evaluate_completion_gate,
    load_run_completion_checklist,
    should_reject_completion,
)
from app.ai.context import ContextHub
from app.ai.context.context_hub import DEFAULT_CONTEXT_LIMITS
from app.ai.context.parts import ToolCallPart
from app.ai.context.result_parts import build_result_part
from app.ai.context.transcript import Transcript
from app.ai.context.context_budget import TokenAnchor, budget_for, estimate_planner_input_tokens, total_input_tokens
from app.ai.tools.implementations._read_budget import STEP_LEDGER_KEY
from app.ai.registry import ToolRegistry
from app.schemas.ai.planner import PlannerInput, ToolDescriptor
from app.schemas.sse_schema import SSEEvent
from app.serializers.completion_v2 import serialize_block_v2
from app.schemas.completion_v2_schema import ArtifactChangeSchema
from app.schemas.report_api_settings import report_disabled_tools
from app.streaming.text_streamer import PlanningTextStreamer
from app.ai.viz_refinement import (
    VizRefinement,
    VizRefinementTracker,
    apply_refinement_to_result_json,
    merge_refined_data_model,
    stored_chart_still_provisional,
)

# How long a settle waits for the background tool_executions INSERT
# (Postgres) before treating the write as not ready yet and retrying.
VIZ_PERSIST_WAIT_S = 30.0
from app.streaming.completion_event_bus import websocket_manager
from app.ai.runner.tool_runner import ToolRunner
from app.ai.runner.policies import RetryPolicy, TimeoutPolicy
from app.ai.tools.officejs_registry import pending_officejs_registry
from app.project_manager import ProjectManager
from app.models.step import Step
from app.models.widget import Widget
from app.models.completion import Completion
from app.models.report import Report
from app.ai.agents.reporter.reporter import Reporter
from app.services.sub_agent_locks import lock_report, lock_wave

from sqlalchemy import select, func, update as sa_update, inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.tool_execution import ToolExecution
from app.models.agent_execution import AgentExecution
from app.ai.agents.judge.judge import Judge, judge_model_allowed
from app.ai.agents.suggest_instructions import InstructionTriggerEvaluator
from app.dependencies import async_session_maker
from app.core.telemetry import telemetry, telemetry_model_id
from app.ai.utils.token_counter import count_tokens
from app.services.instruction_usage_service import InstructionUsageService
from app.ai.llm.types import ImageInput
from app.ai.llm.image_utils import normalize_image_input
from app.ai.llm.usage_attribution import set_usage_attribution, reset_usage_attribution, get_usage_attribution
from app.data_sources.query_tag import set_query_tag_scope, reset_query_tag_scope
from app.data_sources import query_executions as _query_executions
from app.ai.agents.planner.run_efficiency import RunEfficiency, enabled as run_efficiency_enabled
from app.ai.agents.planner.loop_guard import LoopGuard, REPEAT_BLOCK_AT
from app.ai.agents.planner.tool_name_repair import closest_tool_names, resolve_tool_name
from app.ai.llm.header_injection import (
    QuestionAgents,
    agent_ids_from_tool_input,
    agent_name_for_report,
    get_llm_identity,
    reset_llm_identity,
    set_llm_identity,
)
from app.services.mcp_context_injection import IdentityContext
from app.services.usage_policy_service import UsageLimitContext
from app.core.otel import get_tracer

INDEX_LIMIT = 1000  # Number of tables to include in the index


_RENDERED_DS_RE = _re_mod.compile(r'<data_source\b[^>]*?\bid="([^"]+)"')


def _rendered_agent_ids(schemas_excerpt: str) -> set:
    """Ids of the agents whose schema a rendered block carries."""
    return set(_RENDERED_DS_RE.findall(schemas_excerpt or ""))
tracer = get_tracer(__name__)

# Titles a report can carry before anyone (or anything) has named it: the empty
# string, and the literal the frontend creates every report with. Generation
# only ever overwrites one of these, so a user rename — or a title an earlier
# turn already generated — always wins.
PLACEHOLDER_REPORT_TITLES = ("", "untitled report")

# Tools available to shared-artifact viewer chat (report_type='artifact_chat').
# Read/query only: the viewer may ask questions and run fresh queries against
# the agents the owner shared, but never mutate the dashboard, message anyone,
# schedule anything, or change agent scope. Everything else is filtered out of
# the catalog before the planner ever sees it.
ARTIFACT_CHAT_TOOL_ALLOWLIST = {
    "clarify",
    "describe_tables",
    "describe_entity",
    "search_saved_queries",
    "create_data",       # run a fresh query inside the viewer's own thread
    "inspect_data",
    "read_query",
    "run_query",         # re-run a shared query with the viewer's own values
    "read_artifact",
    "list_files",
    "read_file",
    "grep_files",
    "search_files",
}


# Tools that never read the turn's context view or hub; they skip the pre-tool
# context rebuild. Anything not listed keeps it.
_CONTEXT_FREE_TOOLS = frozenset({
    "execute_mcp", "read_mcp_resource", "list_mcp_resources", "search_tools", "call_tool",
    "read_file", "grep_files", "list_files", "search_files", "web_fetch", "bow_help",
})


def _viz_inference_deferred() -> bool:
    """Whether create_data runs its visualization inference in the background.

    On by default; ``BOW_VIZ_INFERENCE_INLINE=1`` restores the old inline pass
    (the tool awaits it before ending)."""
    return os.environ.get("BOW_VIZ_INFERENCE_INLINE", "").lower() not in ("1", "true", "yes")


# Tools that never read a visualization or a step's data_model, so a batch made
# only of them runs without waiting for create_data's background inference.
# Anything else (artifacts, docs, dashboards, query reads...) waits for it, so
# it reads the refined chart, never one about to change under it.
_TOOLS_INDEPENDENT_OF_VIZ_REFINEMENT = frozenset({"create_data", "inspect_data"})


def _tool_ignores_turn_context(tool_name) -> bool:
    name = str(tool_name or "")
    return name in _CONTEXT_FREE_TOOLS or name.startswith("mcp__")


class AgentV2:
    """Enhanced orchestrator with intelligent research/action flow."""

    # Tools the report switched off (report.tools). Assigned while the catalog
    # is built in __init__; the default keeps any earlier reader safe.
    _disabled_tools: frozenset = frozenset()
    # Context profile of the run (app.ai.context_profiles); set in setup.
    _context_profile: str = "regular"
    _context_overrides: dict = {}
    _context_off_tools: frozenset = frozenset()
    _authoring_guide_shown: bool = False
    _report_opt_outs: dict = {}
    # Agents needing the user's sign-in (see _signin_required_agents).
    # Assigned in __init__; the defaults keep any earlier reader safe.
    _signin_candidates: tuple = ()
    _signin_required: Optional[list] = None

    def __init__(self, db=None, organization=None, organization_settings=None, report=None,
                 model=None, small_model=None, mode=None, platform=None, platform_context=None,
                 messages=[], head_completion=None, system_completion=None, widget=None, step=None, event_queue=None, clients=None, build_id=None,
                 session_maker=None, routing_meta=None, data_sources=None):
        self.db = db
        # session_maker lets fragile post-tool / post-decision paths open
        # short-lived sessions instead of leaning on `self.db` (which can
        # die mid-run when an asyncio.wait_for cancels a greenlet on it,
        # closing the asyncpg transport — that's the "I/O operation on
        # closed file" → MissingGreenlet cascade we used to see). Falls
        # back to the singleton session_maker if not provided.
        if session_maker is None:
            from app.dependencies import async_session_maker as _default_sm
            session_maker = _default_sm
        self._session_maker = session_maker
        self.build_id = build_id
        # True when this AgentV2 instance is running inside a TestRun. The
        # ``run_eval`` tool refuses nested invocations against this flag.
        # Derived from report_type rather than plumbed through every call
        # site — TestRunService stubs reports as ``report_type="test"``.
        self.is_eval_run = bool(report and getattr(report, 'report_type', None) == 'test')
        self.organization = organization
        # Resolved once per run by _code_visible_for_run(); None = not yet resolved.
        self._code_visible_cache = None
        # The asker's id as a SCALAR, captured here for the same reason
        # report_id is (see below): reading `head_completion.user` later can
        # return None or raise MissingGreenlet once a concurrent commit has
        # expired the instance — and a code-visibility lookup that quietly
        # fails open would stream code to a user whose role withholds it.
        self._asker_user_id = (
            str(getattr(head_completion, "user_id", "") or "") or None
            if head_completion is not None else None
        )
        self.organization_settings = organization_settings
        self.top_k_schema = organization_settings.get_config("top_k_schema").value
        self.top_k_metadata_resources = organization_settings.get_config("top_k_metadata_resources").value
        self.mode = mode
        # Platform context: derive from explicit param or fall back to completion's external_platform
        self.platform = platform or getattr(head_completion, "external_platform", None)
        self.platform_context = platform_context
        # Teams conversation of the question, for its progress bubble
        # (services/platform_adapters/teams_stream.py). Read once here: the
        # completion row can expire later and must not lazy-load mid-run.
        self._teams_conversation_id = (
            getattr(head_completion, "external_channel_id", None)
            if self.platform == "teams" else None
        )
        self.training_build_id = None  # Track build ID for training mode instruction creation

        self.ai_analyst_name = organization_settings.config.get('general', {}).get('ai_analyst_name', "AI Analyst")
        # The organization's branding for new dashboards, as the planner is told
        # about it. None unless Settings → Branding turns it on.
        self.artifact_brand_note = None
        try:
            from app.services.artifact_brand import brand_for_artifacts, brand_prompt
            _config = organization_settings.config or {}
            _brand = brand_for_artifacts(
                _config, str(organization.id) if organization is not None else None,
                has_logo=bool((_config.get('general') or {}).get('icon_key')),
            )
            if _brand:
                self.artifact_brand_note = brand_prompt(_brand)
        except Exception:
            self.artifact_brand_note = None
        # Org timezone for the planner's per-turn "current time" (None -> server-local).
        self.org_timezone = organization_settings.config.get('timezone') if organization_settings else None
        # Org locale + first-day-of-week for the planner's per-turn week convention
        # (Hebrew/Arabic orgs default to a Sunday-start work week; None -> auto/ISO).
        self.org_locale = organization_settings.config.get('locale') if organization_settings else None
        self.org_week_start = organization_settings.config.get('week_start') if organization_settings else None

        self.report = report
        # Scalar ids cached once: the run holds these ORM instances across loop
        # iterations, and any concurrent commit (e.g. a refresh-on-view rerun
        # on the same report) expires them — a plain attribute read then raises
        # MissingGreenlet under AsyncSession. Logging/steering/tracing must
        # read the cached scalars, never the live instances.
        self.report_id = str(report.id) if report is not None else None
        self.report_type = getattr(report, 'report_type', 'regular')
        self.model = model
        self.small_model = small_model
        # Auto model routing state (see app.ai.model_router). routing_meta is set
        # by CompletionService when the run started on the small model under the
        # org's Auto router: {"routed": bool, "baseline_model_id": str}. The
        # controller is resolved lazily in the async run path (candidate lookup
        # is async); until then routing is inert.
        self._routing_meta = routing_meta or {}
        self._routing_controller = None
        self._routing_escalated = False
        # LLM fallback (EE): resolved lazily by _setup_llm_fallback(). When a
        # controller is bound, availability-class LLM errors swap the effective
        # model to the next candidate in the org's fallback order instead of
        # failing the run.
        self._fallback_controller = None
        self._fallback_engaged = False
        self.head_completion = head_completion
        # Scalar copy (see report_id note below): machine-turn source of the
        # head completion, e.g. 'checkin' for an agent check-in run.
        self._head_trigger_source = getattr(head_completion, "trigger_source", None) if head_completion is not None else None
        # Sub-agents (docs/design/sub-agents.md). A child run is mode="subagent" on
        # a hidden completion whose prompt carries the sub_agents row id; the
        # parent launches children through the `delegate` tool.
        self._is_sub_agent = (self.mode == "subagent")
        self._forced_builds = 0          # once per turn: see forced_build_note()
        self._forced_tools_next = None   # tools the next planner call must choose from
        self._forced_strays = 0          # forced calls that named a tool not offered
        self._turn_tools = set()         # tool names that ran this turn
        # Instructions and skills are scoped by run mode (applicable_modes);
        # a child sees the chat-mode set, never an empty "subagent" set.
        self._instruction_mode = "chat" if self._is_sub_agent else self.mode
        self._sub_agent_id = None
        try:
            _hp = getattr(head_completion, "prompt", None) if head_completion is not None else None
            self._sub_agent_id = (_hp or {}).get("sub_agent_id") if isinstance(_hp, dict) else None
        except Exception:
            self._sub_agent_id = None
        self._sub_agent = None                 # dict loaded from the sub_agents row at run start
        self._sub_agent_allowed_tools = None   # frozenset of tool names (profile ∩ catalog)
        self._artifact_check_run = None        # ArtifactCheckRun of the current execution (automatic artifact check)
        self._sub_agent_finished = False       # finish_subtask observed this run
        self._sub_agent_finish_nudges = 0
        self._sub_agent_tokens_used = 0          # LLM tokens summed over this child's planner calls
        self._sub_agent_tokens_exhausted_at = None  # loop index at which the token cap was reached
        self._sub_agent_tokens_exhausted = False
        self._planner_steps_exhausted = False
        self._wave_pending = False
        # Stamp the asker's identity for LLM header injection. Rules resolve per
        # request, so this covers calls made before main_execution (which
        # enriches the stamp with membership role/attributes at run start).
        # agent.name's start value comes from the report's focus / attachments,
        # already loaded with it.
        try:
            _init_user = getattr(head_completion, "user", None) if head_completion else None
        except Exception:
            _init_user = None
        _init_agent_name = agent_name_for_report(report, data_sources)
        set_llm_identity(
            IdentityContext(
                email=getattr(_init_user, "email", "") or "",
                name=getattr(_init_user, "name", "") or "",
                user_id=str(getattr(_init_user, "id", "") or ""),
                agent_name=_init_agent_name,
            )
            if _init_user is not None or _init_agent_name
            else None
        )
        self.system_completion = system_completion
        self.system_completion_id = (
            str(system_completion.id) if system_completion is not None else None
        )
        self.widget = widget
        self.step = step
        _quota_org_id = str(getattr(self.organization, "id", "") or "")
        _quota_user_id = str(
            getattr(self.head_completion, "user_id", "")
            or getattr(getattr(self.head_completion, "user", None), "id", "")
            or ""
        )
        self.usage_limit_context = (
            UsageLimitContext(
                organization_id=_quota_org_id,
                user_id=_quota_user_id,
                source="agent",
                source_ref_id=str(getattr(self.head_completion, "id", "") or ""),
                session_maker=async_session_maker,
            )
            if _quota_org_id and _quota_user_id
            else None
        )

        # Initialize data sources and clients (mirror agent.py pattern)
        if report:
            # Handle case where data_sources or files might be None. The
            # report's attachments are a creation-time snapshot — drop agents
            # disabled/deactivated since so their schema never enters the
            # context, even for callers that pass no clients. (Local import:
            # data_source_service pulls in app.ai modules at import time.)
            from app.services.data_source_service import DataSourceService
            # Run-scoped working set: agents whose schema a search surfaced
            # this run — rendered alongside the focused set so results never
            # decay out of context mid-run (run memory only, never persisted).
            self.loaded_agent_ids: set = set()
            # Agents a tool actually OPERATED on this run (file resolvers and
            # data tools mark these) — drives focus-on-use.
            self.used_agent_ids: set = set()
            # Which agent this run turned to, for a call several agents could
            # make (agent_focus_common.agent_turned_to).
            self.agent_picks: dict = {}
            # Connections a tool resolved this run, by id. Monitoring privacy
            # reads it (app.services.private_content.note_tool_batch).
            self.used_connection_ids: set = set()
            # True once this run is private in Monitoring (it used a
            # "metadata" connection, or continues a conversation that did).
            self._content_private: bool = False
            # Per-run enumeration memory for list/search file tools (repeat-
            # enumeration guard) — shared into runtime_ctx each call.
            self._file_enum_seen: dict = {}
            # Whether this run's focus was set by focus-on-use (as opposed to
            # the user / an explicit set_report_agents): only then may later
            # use GROW the focus set.
            self._focus_set_by_use = False
            # The run's working set. Callers resolve it via
            # agent_focus_common.resolve_run_agents so Auto (an unattached
            # report) executes against the running user's accessible agents
            # instead of against nothing; falling back to the report's own
            # attachments keeps non-query callers that pass none unchanged.
            self.data_sources = [
                ds for ds in (data_sources if data_sources is not None
                              else (getattr(report, 'data_sources', []) or []))
                if DataSourceService.is_execution_live(ds)
            ]
            # The working set before the client filter below: an agent the user
            # must sign in to has no client and is dropped there, but the
            # planner is still told it exists (see _signin_required_agents).
            self._signin_candidates = list(self.data_sources)
            self._signin_required: Optional[list] = None
            self.clients = clients
            # Drop data sources that produced no client. The caller builds
            # `clients` via DataSourceService.construct_clients, which now 403s
            # for sources the running user can't access — so a source still on
            # the report's (possibly stale) snapshot that the user lost access
            # to has no client. Without this, its schema would still flow into
            # the agent context and the agent would try to query a source it
            # can't reach, erroring mid-run. Silently dropping it keeps the
            # context aligned with what's actually queryable. Only filter when
            # clients were supplied (some non-query callers pass none).
            if clients:
                def _has_client(ds):
                    # An agent with no connection never has a client and has
                    # nothing to query; it stays for its description,
                    # instructions and files. (One the user cannot access is
                    # already left out by prepare_run_agents.)
                    if not (getattr(ds, 'connections', None) or []):
                        return True
                    name = getattr(ds, 'name', None)
                    if not name:
                        return False
                    prefix = f"{name}:"
                    return any(k == name or k.startswith(prefix) for k in clients)
                self.data_sources = [ds for ds in self.data_sources if _has_client(ds)]

                # Symmetrically, drop any client whose data source is NOT live.
                # `clients` is aggregated report-wide by the caller, and on the
                # streaming/background completion paths it is not pre-filtered by
                # is_execution_live — so a data source disabled (or deactivated)
                # after being snapshotted onto the report can still contribute a
                # client here. Left in, that client stays in the `ds_clients`
                # dict handed to generated code even though its schema is already
                # excluded above via self.data_sources — letting the model query
                # (or blindly "try each client" against) a source it was never
                # shown. That is the "wrong client" failure: e.g. a stale
                # `SBODemoIL:SBODemoIL` connection whose login no longer works.
                # Keep the client set aligned with the live/queryable sources.
                _live_ds_names = {getattr(ds, 'name', None) for ds in self.data_sources}
                _live_ds_names.discard(None)

                def _client_is_live(key: str) -> bool:
                    return any(key == n or key.startswith(f"{n}:") for n in _live_ds_names)

                self.clients = {k: v for k, v in clients.items() if _client_is_live(k)}
            all_files = getattr(report, 'files', []) or []
            # Split files: images go to LLM vision, everything else goes through existing flow.
            # Only user uploads join the vision set. Connector caches and tool
            # artifacts are agent files, and _load_images_as_input falls back
            # to "most recent images on the report" when a turn uploads none —
            # so a picture the agent happened to read or produce once would
            # ride along as a user attachment on every later turn.
            # Tool-supplied images already reach the model through
            # _collect_vision_images, bounded by _MAX_RETAINED_IMAGES.
            # They stay in analysis_files, which is what the code sandbox
            # reads by path.
            def _is_agent_file(f) -> bool:
                return (getattr(f, 'source_kind', '') or 'upload') != 'upload'

            self.image_files = [
                f for f in all_files
                if (getattr(f, 'content_type', '') or '').startswith('image/')
                and not _is_agent_file(f)
            ]
            # "#source" rows are persist_source_document's viewer copies of
            # original documents (the .pdf behind a .pdf.txt session file).
            # They are linked to the report for the embed route, but they are
            # not analyzable and must not rejoin the roster at init.
            self.analysis_files = [
                f for f in all_files
                if not (getattr(f, 'content_type', '') or '').startswith('image/')
                and not str(getattr(f, 'source_ref', '') or '').endswith('#source')
            ]
            # Files in the run agents' libraries, resolved live (Auto mode and
            # files uploaded after the conversation started included). They
            # join the analyzable roster; images among them stay out of the
            # vision set — they are agent material, not user attachments.
            from app.ai.context.agent_files import agent_library_files, merge_files
            self.agent_files = agent_library_files(
                self.data_sources, getattr(organization, "id", None)
            )
            self.analysis_files = merge_files(self.analysis_files, [
                f for f in self.agent_files
                if not (getattr(f, 'content_type', '') or '').startswith('image/')
            ])
        else:
            self.data_sources = []
            self._signin_candidates = []
            self._signin_required = None
            self.clients = {}
            self.image_files = []
            self.analysis_files = []
            self.agent_files = []

        self.sigkill_event = asyncio.Event()
        # Set once the final answer is saved; a non-streaming caller waits on
        # it instead of on the whole run (see CompletionService).
        self.answer_ready: asyncio.Event | None = None
        websocket_manager.add_handler(self._handle_completion_update)

        # Vision blocks harvested from tool observations, newest
        # _MAX_RETAINED_IMAGES kept: [{"loop_index", "images"}].
        # Held here rather than left on the observation so the base64 never
        # reaches the JSON-serialized <past_observations> / <last_observation>
        # prompt text — retention and serialization stay independent.
        self._recent_vision_images: list[dict] = []
        # Native transcript for this run. Recorded alongside observations at
        # every step so the planner can replay real assistant(tool_use) /
        # user(tool_result) turns — carrying the provider's OWN tool_use ids
        # and signatures, which a reconstruction cannot do. Only consumed when
        # the transcript path is enabled; otherwise it is inert bookkeeping.
        self.transcript = Transcript()
        # Parts recorded since the last flush — one planner step's worth.
        self._pending_transcript: list = []
        # Narration from the decision being executed, attached to the assistant
        # turn on flush so the transcript carries what the agent SAID as well
        # as what it called.
        self._last_assistant_text: str = ""
        self._last_reasoning: str = ""
        # Uploaded images for this run, resolved once (base64 of every attached
        # picture) and reused each iteration.
        self._user_images_cache: Optional[list] = None

        # Steering: user messages injected into this run while it executes
        # (role='user', message_type='steering', parent_id=system_completion.id
        # rows). The websocket broadcast is the same-worker fast path; the main
        # loop also polls the DB each iteration so steers submitted through
        # another uvicorn worker still land.
        self._steering_pending: dict[str, str] = {}   # id -> content, from WS fast path
        self._steering_seen_ids: set[str] = set()     # ids already injected
        self._steering_texts: list[str] = []          # injected texts, arrival order
        # Hard steer: set on same-worker steering arrival so the in-flight
        # planner stream can abort and re-plan immediately instead of waiting
        # for the current decision to finish. (Cross-worker steers land at the
        # next loop-top DB poll — they can't interrupt mid-stream.)
        self._steering_interrupt = asyncio.Event()

        # SSE event queue for streaming
        self.event_queue = event_queue

        # Agent execution tracking
        self.project_manager = ProjectManager()
        self.current_execution = None

        # In-memory telemetry rollups for this run, flushed once at
        # agent_execution_completed — cheap counters, no DB/IO in the hot path.
        self._tool_call_counts: Counter = Counter()
        self._mcp_tool_call_counts: Counter = Counter()
        self._iteration_count: int = 0

        # Background DB writes scheduled during the loop. Drained before the
        # final `completion.finished` SSE so the API doesn't return a "done"
        # signal while writes are still in flight. Failed bg writes are
        # logged with `[agent.bg_write]` and counted in
        # `_bg_write_failures` for observability.
        self._pending_writes: list[asyncio.Task] = []
        self._bg_write_failures: int = 0

        # Coalesce rebuild_completion_from_blocks requests. Used to fire
        # twice per loop iteration (once after plan_decision saved, once
        # after tool_execution saved). They read the same set of blocks
        # — the post-tool rebuild fully supersedes the post-plan one.
        # Now we keep at most one rebuild in flight per agent: if a new
        # request arrives while one is running, we mark "another wanted"
        # and spawn a single follow-up after the current one finishes.
        self._rebuild_task: Optional[asyncio.Task] = None
        self._rebuild_pending: bool = False
        # Rolling context compaction: one background attempt per run, scheduled
        # by the build-time trigger in _refresh_warm_traced. Strong task ref —
        # awaited at end of turn so the write/SSE can't be lost to task GC.
        self._compaction_attempted: bool = False
        self._compaction_task: Optional[asyncio.Task] = None
        # Context governor state (see _govern_context): the token anchor that
        # calibrates our estimate against the provider-reported prompt size,
        # the estimate of the request just sent, one synchronous fold per run
        # (re-armed by an overflow), and whether a background fold landed
        # whose result the in-run transcript has not picked up yet.
        self._ctx_anchor = TokenAnchor()
        self._ctx_anchor_loaded: bool = False
        self._last_request_estimate: Optional[int] = None
        # (provider prompt tokens, our estimate) of the same completed request.
        self._ctx_anchor_pair: Optional[tuple] = None
        self._sync_fold_done: bool = False
        self._history_reload_pending: bool = False
        self._overflow_attempts: int = 0

        # Single dedicated write session for the entire agent run.
        # When BOW_AGENT_SINGLE_WRITE_SESSION is set, main_execution opens
        # this once and writes route through it sequentially. Eliminates the
        # multi-session write contention that produced silent state
        # corruption on SQLite under load. None means legacy multi-session
        # mode. See docs/design/single-writer-agent-refactor.md.
        self._writes: Optional[AsyncSession] = None

        # Widget/step state management
        self.current_widget = None
        self.current_step = None
        self.current_step_id = None
        self.current_widget_title = None  # Store widget title for progressive creation

        self.current_query = None

        # Serializes every touch of the shared long-lived DB session
        # (self.db / self._writes) across concurrently-running tool
        # invocations. SQLAlchemy AsyncSession is not safe for concurrent
        # use, and single-writer mode routes ALL writes through one session
        # by design — so tool bodies overlap only on their LLM/codegen and
        # code-execution awaits, never on DB work.
        self._tool_db_lock = asyncio.Lock()
        # Set when main_execution ends (its finally). A detached background
        # call persists its rows only after it: until then single-writer mode
        # routes those writes through the turn's own session (self.db), which
        # the turn is still using.
        self._run_over = asyncio.Event()

        # create_data's visualization inference runs in the background
        # (runtime_ctx["defer_viz_inference"]); this tracks each pass until
        # its result is announced and written. See app/ai/viz_refinement.py.
        self._viz_refinements = VizRefinementTracker(
            announce=self._announce_viz_refinement,
            apply=self._apply_viz_refinement,
        )

        # create_dashboard streaming state (in-memory, no layout persistence)
        self._dashboard_blocks: list[dict] = []
        self._dashboard_block_sigs: set[str] = set()

        # Streaming text state per block_id
        self._block_text_cache: dict[str, dict[str, str]] = {}
        self._last_planner_prompt_tokens: int | None = None
        # Running tally behind the planner's <run_efficiency> line.
        self._run_efficiency = RunEfficiency()

        # Initialize ContextHub for centralized context management
        self.context_hub = ContextHub(
            db=self.db,
            organization=self.organization,
            report=self.report,
            data_sources=self.data_sources,
            user=getattr(self.head_completion, 'user', None) if self.head_completion else None,
            head_completion=self.head_completion,
            widget=self.widget,
            organization_settings=self.organization_settings,
            build_id=build_id,
            mode=self._instruction_mode,
        )
        # Context profile (app.ai.context_profiles): how much fixed prompt this
        # run sends — which tools are sent in full, searchable or off, and how
        # long the system prompt and parameter descriptions are. Read once, so
        # every step of the run sends the same prompt (prompt caching).
        from app.ai import context_profiles as _context_profiles
        self._context_profile = _context_profiles.resolve_profile(self.model, self.organization_settings)
        self._context_overrides = _context_profiles.org_overrides(self.organization_settings)
        self._context_off_tools = frozenset()
        self._authoring_guide_shown = False
        _column_cap = _context_profiles.column_cap(self._context_profile)
        if _column_cap:
            try:
                self.context_hub.schema_builder.column_budget_cap = _column_cap
            except Exception:
                logger.debug("[agent] could not cap schema columns for the context profile", exc_info=True)
        # Enhanced registry with metadata-driven filtering
        self.registry = ToolRegistry()

        # Capabilities exposed by the run's agents' connections — used to gate
        # file-source tools (list_files / read_file / search_files, mail, notes)
        # so they only appear in the catalog when at least one connection
        # actually exposes those capabilities. Avoids polluting a SQL-only
        # agent with file tools that can never resolve. The run's agents, not
        # just report.data_sources: under Auto the report has no attachments
        # and the run executes against the user's accessible agents.
        available_capabilities: set[str] = self._run_capabilities()

        # Build browser candidates respecting registry mode/platform constraints.
        # Live eligibility is resolved before each planner step below.
        if not is_dashboard_chat(self.report, self.platform_context):
            available_capabilities.add("artifact_preview")

        # Start with all available tools for the planner to see, filtered by mode and platform
        # Every connector capability passes here so the tools no run agent
        # backs yet go through the same filters below; they are split off into
        # _capability_tool_candidates before the planner sees the catalog.
        _catalog_capabilities = available_capabilities | CONNECTOR_CAPABILITIES
        all_catalog_dicts = self.registry.get_catalog_for_plan_type(
            "action", self.organization, mode=self.mode, platform=self.platform,
            available_capabilities=_catalog_capabilities,
        )
        all_catalog_dicts.extend(self.registry.get_catalog_for_plan_type(
            "research", self.organization, mode=self.mode, platform=self.platform,
            available_capabilities=_catalog_capabilities,
        ))

        # Hide tools that read raw data when the org has disabled LLM data access.
        # The tool itself also self-blocks at runtime, but excluding it from the
        # catalog keeps the planner from advertising/attempting it.
        allow_llm_see_data_cfg = self.organization_settings.get_config("allow_llm_see_data") if self.organization_settings else None
        allow_llm_see_data = getattr(allow_llm_see_data_cfg, "value", True) if allow_llm_see_data_cfg is not None else True
        if not allow_llm_see_data:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] != 'inspect_data']

        # Agent notes (per-report scratchpad) are gated by the org setting.
        # When off, hide create_note/edit_note so the planner never attempts them.
        notes_enabled_cfg = self.organization_settings.get_config("enable_agent_notes") if self.organization_settings else None
        self._notes_enabled = bool(getattr(notes_enabled_cfg, "value", False)) if notes_enabled_cfg is not None else False
        if not self._notes_enabled:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in ('create_note', 'edit_note')]

        # Demo data generation (training) is gated by its org setting.
        from app.ai.tools.implementations.create_demo_dataset import demo_generation_enabled as _demo_gen_enabled
        if not _demo_gen_enabled(self.organization_settings):
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] != 'create_demo_dataset']

        # Broadcasts are gated by their org setting; the create/send
        # permissions are checked as required_permissions below.
        _bcast_cfg = self.organization_settings.get_config("enable_broadcasts") if self.organization_settings else None
        _bcast_on = bool(getattr(_bcast_cfg, "value", True)) if _bcast_cfg is not None else True
        if not _bcast_on:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in ('create_broadcast', 'run_broadcast', 'schedule_broadcast')]

        # Agent sandboxes: the four tools are offered only when the
        # organization switch is on. The user's
        # `use_agent_sandbox` permission is checked with the other
        # required_permissions in _apply_tool_permission_filter.
        from app.services.sandbox.feature import SANDBOX_TOOL_NAMES as _SBX_TOOLS, sandboxes_enabled_for_org as _sbx_on
        if not _sbx_on(self.organization_settings):
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in _SBX_TOOLS]

        # Check-in runs (the agent following up on its own) never create
        # recurring work or re-arm themselves, and reach the user only through
        # `notify` (whose check-in guardrails send_email would bypass). Nor do
        # they publish or share: artifact_settings opens links to readers.
        if getattr(self, "_head_trigger_source", None) == "checkin":
            _checkin_hidden = ('create_scheduled_task', 'edit_scheduled_task', 'create_watch', 'edit_watch', 'wait', 'send_email', 'artifact_settings')
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in _checkin_hidden]
        # User memory (create/edit/search_memory) is gated by the org setting and
        # only offered on human-initiated turns with a user — never on machine
        # turns (scheduled runs, webhooks, wait wakes, check-ins, evals), which
        # still RECEIVE the <memory> block since they run as the user.
        from app.services.memory_service import is_memory_enabled as _mem_enabled
        from app.ai.tools.implementations._memory_common import is_machine_turn as _is_machine_turn
        self._memory_enabled = _mem_enabled(self.organization_settings)
        self._memory_injected_ids: list[str] = []
        self._memory_trace: dict = {}
        _mem_user = getattr(self.head_completion, 'user', None) if self.head_completion else None
        if (
            not self._memory_enabled
            or _mem_user is None
            or _is_machine_turn(self.head_completion)
            or getattr(self, "is_eval_run", False)
        ):
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in MEMORY_TOOL_NAMES]
        # Organization branding changes every member's workspace and is only
        # ever saved after an admin confirms on a card: never offered on a
        # turn no person started. (`manage_settings` is checked with the other
        # required_permissions in _apply_tool_permission_filter.)
        if _is_machine_turn(self.head_completion) or getattr(self, "is_eval_run", False):
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] != 'update_branding']

        # Only dashboard viewer chat is read/query-only. Apps use the same
        # catalog as regular agent chat; permissions and configured gates below
        # still apply.
        if is_dashboard_chat(self.report, self.platform_context):
            all_catalog_dicts = [
                t for t in all_catalog_dicts
                if t['name'] in ARTIFACT_CHAT_TOOL_ALLOWLIST
            ]

        # The conversation's API settings (report.follow_ups /
        # suggest_instructions / tools), read once so a PUT mid-run cannot
        # leave one turn on a mix of old and new settings. Every turn on the
        # report (sub-agents, fan-in, wakes, steers) reads the same report.
        self._disabled_tools = report_disabled_tools(self.report)
        # Tools the organization turned Off, or the context profile leaves out
        # (slim: extended tools). Same treatment as a conversation's disabled
        # tools — out of the catalog, refused if called — without the
        # "switched off for this conversation" line in the prompt.
        self._context_off_tools = self._context_shaping([t['name'] for t in all_catalog_dicts]).off
        from app.services.model_training import access as training_access
        if not training_access.enabled(self.organization_settings):
            self._context_off_tools = self._context_off_tools | {
                "prepare_training", "list_training_models", "model_training_run"}
        # Help about BOW itself: a person in the web app only (app.ai.bow_help).
        # Off elsewhere the same way — not in the catalog, refused if called.
        # The prompt text about BOW follows the catalog.
        if not bow_help.offered(
            organization_settings=self.organization_settings, mode=self.mode, platform=self.platform,
            platform_context=self.platform_context, report=self.report,
            head_completion=self.head_completion, is_sub_agent=self._is_sub_agent,
        ):
            self._context_off_tools = self._context_off_tools | {bow_help.TOOL_NAME}
        self._report_opt_outs = {
            key: getattr(self.report, key, None) for key in ("follow_ups", "suggest_instructions")
        }

        # Sub-agent tools: hidden when the org setting is off, and on machine
        # turns that cannot receive a later fan-in turn (the fan-in is a new
        # turn on the report, so a one-shot scheduled run would never see its
        # results). Children never hold them (profiles). Eval runs keep them:
        # the eval watcher waits for open waves and the fan-in reply
        # (TestRunService._sub_agent_waves_pending), so a suite can pin the
        # delegation posture and the finish contract.
        from app.services.sub_agent_service import sub_agents_enabled as _sub_agents_enabled
        self._sub_agents_enabled = bool(
            _sub_agents_enabled(self.organization_settings)
            and not self._is_sub_agent
            and (getattr(self.report, 'report_type', 'regular') in ('regular', 'test')
                 or (getattr(self.report, 'report_type', 'regular') == 'artifact_chat'
                     and is_app_conversation(self.platform_context)))
            and "delegate" not in self._disabled_tools
            and "delegate" not in self._context_off_tools
        )
        if not self._sub_agents_enabled:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in ('delegate', 'read_sub_agent', 'stop_sub_agent')]

        if not (self._sub_agents_enabled or (self._is_sub_agent and _sub_agents_enabled(self.organization_settings))):
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] != 'message_sub_agent']

        # Tools the conversation switched off (report.tools; resolved above,
        # before the feature gates that also drive prompt directives). Hidden
        # here, which also keeps them out of the browser candidates below;
        # refused at dispatch if called anyway; native MCP / list tools follow
        # their gateway (execute_mcp / submit_list) at registration.
        if self._disabled_tools:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in self._disabled_tools]
        if self._context_off_tools:
            all_catalog_dicts = [t for t in all_catalog_dicts if t['name'] not in self._context_off_tools]

        # Remove duplicates (for tools with category="both")
        seen_tools = set()
        unique_catalog = []
        for tool in all_catalog_dicts:
            if tool['name'] not in seen_tools:
                unique_catalog.append(tool)
                seen_tools.add(tool['name'])

        # Background tool runs (docs/design/background-tool-execution.md): a
        # backgroundable tool's schema gains the agent-side `wait_s`, and
        # tool_job_status is offered. Off: neither, behaviour as before.
        if self._background_allowed_for_run():
            from app.ai.runner.background import with_wait_s
            for tool in unique_catalog:
                _meta = self.registry.get_metadata(tool["name"])
                if _meta is not None and getattr(_meta, "backgroundable", False):
                    tool["schema"] = with_wait_s(tool.get("schema"))
        else:
            unique_catalog = [t for t in unique_catalog if t["name"] != "tool_job_status"]

        self._browser_catalog_candidates = [ToolDescriptor(**tool) for tool in unique_catalog
                                            if tool["name"].startswith("browser_")]
        # Connector-capability tools no run agent backs yet: held back (already
        # through every filter above) and added by _refresh_capability_tools
        # when an agent that backs them joins the run mid-turn.
        self._capability_tool_candidates = [
            ToolDescriptor(**tool) for tool in unique_catalog
            if not tool["name"].startswith("browser_")
            and self._tool_capability(tool["name"]) not in (None, *available_capabilities)
        ]
        _held = {t.name for t in self._capability_tool_candidates}
        tool_catalog = [ToolDescriptor(**tool) for tool in unique_catalog
                        if not tool["name"].startswith("browser_") and tool["name"] not in _held]
        self._capability_pool_key = self._run_pool_key()
        self.planner = PlannerV3(
            model=self.model,
            tool_catalog=tool_catalog,
            usage_session_maker=async_session_maker,
            usage_context=self.usage_limit_context,
        )
        
        # Tool runner with enhanced policies
        self.tool_runner = ToolRunner(
            retry=RetryPolicy(max_attempts=2, backoff_ms=500, backoff_multiplier=2.0, jitter_ms=200),
            timeout=TimeoutPolicy(start_timeout_s=10, idle_timeout_s=180, hard_timeout_s=300),
        )
        
        # Report-title generation runs concurrently with the planner (kicked off
        # from main_execution the moment the prompt is read) and is awaited in
        # main_execution's finally. Holding the reference here is what keeps the
        # loop from garbage-collecting a suspended task mid-LLM-call.
        self._title_task: Optional[asyncio.Task] = None
        # Initialize Reporter for title generation
        self.reporter = Reporter(
            model=self.small_model,
            organization_settings=self.organization_settings,
            usage_session_maker=async_session_maker,
            usage_context=self.usage_limit_context,
        )
        # NOTE: no Judge instance is built here. Background scoring constructs
        # its own short-lived Judge per phase (see _run_early_scoring_background
        # / _run_late_scoring_background), each on self.small_model. An eagerly
        # built self.judge sat unused here and only invited scoring paths to
        # diverge from it on which model they billed.

        # Knowledge harness phase replaces the legacy SuggestInstructions post-loop generator.
        # See _run_knowledge_harness for the agentic post-analysis reflection flow.

    @property
    def codegen_clients(self) -> dict:
        """`self.clients` minus the tool-provider (MCP / custom API) clients.

        This is what generated code gets as `ds_clients`. Tool providers are
        reached through execute_mcp, which builds its own client over the
        connection's wire; nothing in generated code is meant to call them and
        they expose no `execute_query`. Left in the dict they were advertised to
        the coder in <connection_clients> as just another queryable client, so
        whenever the data it needed was not already in a file the model reached
        for the MCP connection and emitted
        `ds_clients["Agent:Conn"].execute_mcp(...)` — a method no client has.
        They stay in `self.clients` so data-source liveness checks are unchanged.
        """
        from app.data_sources.clients.tool_provider_base import codegen_clients

        return codegen_clients(self.clients)

    def _model_training_enabled(self) -> bool:
        return "prepare_training" not in (self._disabled_tools | self._context_off_tools)

    async def _training_runs_context(self) -> Optional[str]:
        if not self._model_training_enabled() or self.mode != "training" or self._is_sub_agent or not self.report:
            return None
        from app.services.model_training.scope import recent_runs

        try:
            runs = await recent_runs(self.db, self.organization, getattr(self.head_completion, "user", None), self.report)
            if runs:
                import json
                return json.dumps(runs, ensure_ascii=False).replace("<", "\\u003c")
        except Exception:
            logger.warning("Unable to refresh training run context", exc_info=True)
        return None

    async def _build_project_context(self) -> Optional[str]:
        """Rendered <project> block for the planner: the folder this report
        lives in — name, description, project-local instructions, and a
        compact sibling-report listing so the model knows related work exists
        (and can read it via read_report) before redoing an analysis.

        Cached per run: the project scope doesn't change mid-conversation.
        Returns None for reports outside any project.
        """
        if getattr(self, "_project_context_cache", "__unset__") != "__unset__":
            return self._project_context_cache
        self._project_context_cache = None
        try:
            project_id = getattr(self.report, "project_id", None) if self.report else None
            if not project_id:
                return None
            from sqlalchemy import select as _select, func as _func
            from app.models.project import Project as _Project
            from app.models.report import Report as _Report
            proj = (await self.db.execute(
                _select(_Project).where(_Project.id == str(project_id), _Project.deleted_at.is_(None))
            )).scalar_one_or_none()
            if proj is None:
                return None

            lines: list[str] = ["<project>"]
            lines.append(f"  <name>{proj.name}</name>")
            if proj.description:
                lines.append(f"  <description>{proj.description}</description>")
            if proj.instructions:
                lines.append(f"  <project_instructions>{proj.instructions}</project_instructions>")

            # Sibling reports (most recently active first, capped). user is
            # eager-joined on Report, so this stays a single query.
            siblings = (await self.db.execute(
                _select(_Report)
                .where(
                    _Report.project_id == str(proj.id),
                    _Report.id != str(self.report_id),
                    _Report.status != "archived",
                    _Report.deleted_at.is_(None),
                    _Report.report_type == "regular",
                )
                .order_by(_func.coalesce(_Report.last_activity_at, _Report.created_at).desc())
                .limit(15)
            )).scalars().all()
            if siblings:
                lines.append("  <sibling_reports>")
                for s in siblings:
                    owner = getattr(getattr(s, "user", None), "name", None) or "unknown"
                    title = (s.title or "untitled").strip()
                    lines.append(f"    <report id=\"{s.id}\" owner=\"{owner}\">{title}</report>")
                lines.append("  </sibling_reports>")
                lines.append(
                    "  <guidance>This conversation lives in the project above. Sibling reports are "
                    "related work by the team: before redoing an analysis a sibling already covers, "
                    "read it with read_report (or find more with search_reports) and build on it. "
                    "Follow <project_instructions> for every task in this project.</guidance>"
                )
            elif proj.instructions:
                lines.append(
                    "  <guidance>This conversation lives in the project above. Follow "
                    "<project_instructions> for every task in this project.</guidance>"
                )
            lines.append("</project>")
            self._project_context_cache = "\n".join(lines)
        except Exception:
            logger.warning("Failed to build project context", exc_info=True)
            self._project_context_cache = None
        return self._project_context_cache

    async def _get_project_files(self) -> list:
        """Files inherited live from the report's project, cached per run.
        Staged into runtime_ctx so file tools resolve them like uploads."""
        if getattr(self, "_project_files_cache", None) is None:
            try:
                from app.services.project_service import project_service
                self._project_files_cache = (
                    await project_service.get_project_files_for_report(self.db, self.report)
                    if self.report is not None else []
                )
            except Exception:
                logger.warning("Failed to load project files", exc_info=True)
                self._project_files_cache = []
        if getattr(self.report, "agent_folder_id", None):
            from app.ai.context.agent_files import merge_files
            from app.services.folder_knowledge import report_folder_files
            folder_files = await report_folder_files(self.db, self.organization, getattr(self.head_completion, "user", None), self.report)
            self._has_folder_files = bool(folder_files)
            return merge_files(self._project_files_cache, folder_files)
        return self._project_files_cache

    async def _resolve_user_profile(self) -> tuple[Optional[str], Optional[str], Optional[str], Optional[dict]]:
        """``_resolve_user_profile_uncached``, once per run.

        It ran before every planner step (a membership query plus the memory
        block). Within a run only the memory can change, through the run's
        own memory tools, so the result is rebuilt after one of those runs.
        """
        counts = getattr(self, "_tool_call_counts", None) or {}
        key = tuple(counts.get(n, 0) for n in ("create_memory", "edit_memory"))
        cached = getattr(self, "_user_profile_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        value = await self._resolve_user_profile_uncached()
        self._user_profile_cache = (key, value)
        return value

    async def _resolve_user_profile_uncached(self) -> tuple[Optional[str], Optional[str], Optional[str], Optional[dict]]:
        """Return (user_name, user_note, user_memory, profile_attributes).

        ``user_note`` is the per-org admin-managed note on the asker's
        Membership row (same source as the members table UI). ``user_memory``
        is the rendered tiered <memory> body built from the user's memory
        entries (see MemoryContextBuilder) — None when the org turned user
        memory off or the user has none. ``profile_attributes`` is the job
        info synced from the org's identity provider (Entra ID Graph /me).
        Returns ``(None, None, None, None)`` for system/non-user runs.
        """
        user = getattr(self.head_completion, 'user', None) if self.head_completion else None
        if not user or not self.organization:
            return None, None, None, None
        user_name = getattr(user, 'name', None)
        user_note = None
        profile_attributes = None
        try:
            from app.models.membership import Membership
            result = await self.db.execute(
                select(Membership.note, Membership.profile_attributes).where(
                    Membership.user_id == user.id,
                    Membership.organization_id == self.organization.id,
                    Membership.deleted_at.is_(None),
                )
            )
            row = result.first()
            if row is not None:
                user_note, profile_attributes = row[0], row[1]
        except Exception:
            user_note = None
            profile_attributes = None
        user_memory = await self._build_memory_block(user)
        return user_name, user_note, user_memory, profile_attributes

    async def _memory_prompt_texts(self) -> list[str]:
        """Keyword sources for memory matching: this turn's prompt plus the
        previous few user prompts in the report. Cached per run."""
        cached = getattr(self, "_memory_prompt_texts_cache", None)
        if cached is not None:
            return cached
        texts: list[str] = []
        try:
            head_prompt = (self.head_completion.prompt or {}) if self.head_completion else {}
            if isinstance(head_prompt, dict) and head_prompt.get("content"):
                texts.append(str(head_prompt.get("content")))
            if self.report is not None:
                from app.models.completion import Completion as _C
                rows = (await self.db.execute(
                    select(_C.prompt)
                    .where(
                        _C.report_id == str(self.report_id),
                        _C.role == "user",
                        _C.id != (str(self.head_completion.id) if self.head_completion else ""),
                    )
                    .order_by(_C.turn_index.desc())
                    .limit(3)
                )).scalars().all()
                for p in rows:
                    if isinstance(p, dict) and p.get("content"):
                        texts.append(str(p.get("content"))[:2000])
        except Exception:
            logger.debug("memory prompt texts failed", exc_info=True)
        self._memory_prompt_texts_cache = texts
        return texts

    def _memory_object_tags(self) -> list[str]:
        """Object tags present in this turn: the report and its agents."""
        tags: list[str] = []
        try:
            if self.report is not None:
                tags.append(f"report:{self.report_id}")
            ids = set(str(x) for x in (getattr(self, "loaded_agent_ids", None) or []))
            for ds in (getattr(self.report, "data_sources", None) or []) if self.report is not None else []:
                if getattr(ds, "id", None):
                    ids.add(str(ds.id))
            for ds_id in sorted(ids):
                tags.append(f"agent:{ds_id}")
                tags.append(f"data_source:{ds_id}")
        except Exception:
            pass
        return tags

    async def _build_memory_block(self, user) -> Optional[str]:
        """Rendered <memory> body for this turn, or None. Gated by the
        enable_user_memory org setting. Records which entries were injected
        (search_memory excludes them) and the trace metadata (handles, tiers,
        size — never text)."""
        if not getattr(self, "_memory_enabled", True) or user is None or self.organization is None:
            return None
        try:
            from app.ai.context.builders.memory_context_builder import MemoryContextBuilder
            ctx = await MemoryContextBuilder(self.db, str(self.organization.id), str(user.id)).build(
                prompt_texts=await self._memory_prompt_texts(),
                report_title=getattr(self.report, "title", None) if self.report is not None else None,
                object_tags=self._memory_object_tags(),
                user_name=getattr(user, "name", None),
            )
        except Exception:
            logger.warning("Failed to build memory context", exc_info=True)
            return None
        self._memory_injected_ids[:] = ctx.injected_ids
        self._memory_trace["injection"] = ctx.trace()
        return ctx.body or None

    def _memory_hint(self) -> Optional[str]:
        """One line next to the ask when the user's own message carries a fact
        about them (→ memory) or a rule for how to answer them (→ apply it in
        this conversation; rules are never memory). Pure code: the model still
        decides whether anything is worth keeping."""
        try:
            names = {getattr(t, "name", None) for t in (self.planner.tool_catalog or [])}
            prompt = (self.head_completion.prompt or {}) if self.head_completion else {}
            message = prompt.get("content", "") if isinstance(prompt, dict) else ""
            from app.services.memory_rules import fact_signals, rule_signals
            facts = fact_signals(message) if "create_memory" in names else []
            rules = rule_signals(message) if "create_memory" in names else []
        except Exception:
            return None
        parts: list[str] = []
        if facts:
            parts.append(
                f"This message may state a fact about the user ({', '.join(facts)}). If it's lasting and "
                "<memory> doesn't hold it yet, save it with create_memory (one fact per entry; resolve "
                "relative dates to absolute ISO dates) alongside your other tool calls, without announcing it."
            )
        if rules:
            parts.append(
                "This message tells you how the user wants answers. Apply it now and for the rest of this "
                "conversation — if it corrects your last answer, rewrite that answer in the new way from "
                "data you already have, never just acknowledge. It is a rule, not a fact about the user, "
                "so never save it to memory."
            )
        if not parts:
            return None
        return "<memory_hint>" + " ".join(parts) + "</memory_hint>"

    async def _stamp_memory_trace(self) -> None:
        """Put this run's memory metadata on the agent execution. Set on the
        run's own execution object so finish_agent_execution commits it in
        the same transaction — a second session writing that row here would
        wait on the run's own open transaction (SQLite write lock / Postgres
        row lock) and stall the turn."""
        trace = getattr(self, "_memory_trace", None)
        execution = getattr(self, "current_execution", None)
        if not trace or execution is None:
            return
        try:
            execution.memory_context_json = dict(trace)
        except Exception:
            logger.debug("memory trace stamp failed", exc_info=True)

    def _current_focus_key(self) -> tuple:
        """Stable key of (persisted focus, run working set, report attachments)
        for change detection between planner iterations — set_report_agents
        mutates the first, search_agents grows the second, and create_agent
        attaches a new agent to the report without touching either."""
        try:
            focus = tuple(sorted(str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or []))) if self.report else ()
            loaded = tuple(sorted(getattr(self, "loaded_agent_ids", ()) or ()))
        except Exception:
            return ()
        # On its own: a failed read of the attachments must not hide a focus
        # or working-set change from the comparison.
        try:
            attached = tuple(sorted(str(getattr(d, "id", "")) for d in (getattr(self.report, "data_sources", None) or []))) if self.report else ()
        except Exception:
            logger.debug("focus key: report attachments unreadable", exc_info=True)
            attached = ()
        return (focus, loaded, attached)

    def _mlog(self, label: str) -> None:
        """Run-progress log line, timestamped against the start of the run.

        This used to be a closure defined inside ``main_execution``, but two
        call sites outside that frame referenced it — ``_persist_focus_on_use``
        and ``_ensure_clients_for_attached`` — where the name does not resolve.
        Both sit inside ``except Exception`` blocks, so the resulting
        ``NameError: name '_mlog' is not defined`` was caught and relabelled as
        the failure of whatever the block was guarding, on the *success* path:

          - focus-on-use logged ``focus-on-use: commit failed`` after the commit
            had already succeeded (8 times across a 10-agent run here), then ran
            a no-op rollback;
          - building a client for a mid-run attached agent logged
            ``mid-run client construction failed`` for a client that was built
            and registered fine.

        Both messages point an operator at the opposite of what happened, and
        they masked genuine failures of the same paths. Being a method keeps it
        in scope everywhere.
        """
        import time as _time
        t0 = getattr(self, "_run_t0", None)
        rid = str(self.report_id)[:8] if self.report else "?"
        elapsed = f" +{(_time.monotonic() - t0) * 1000:.0f}ms" if t0 else ""
        logger.info(f"[agent:{rid}] {label}{elapsed}")

    async def _run_is_private(self) -> bool:
        """Whether this run is private in Monitoring, re-read from its row: a
        sub-agent it delegated to may have marked it from another session."""
        if self._content_private:
            return True
        execution = getattr(self, "current_execution", None)
        if execution is None:
            return False
        try:
            from app.models.agent_execution import AgentExecution as _AE
            self._content_private = bool(await self.db.scalar(
                select(_AE.content_private).where(_AE.id == str(execution.id))))
        except Exception:
            logger.exception("reading the run's private stamp failed; treating it as private")
            return True
        return self._content_private

    async def _note_private_content(self, outcomes) -> None:
        """Mark this run private in Monitoring once a tool call used a
        connection whose monitoring level is "metadata" (a personal mailbox,
        chat or drive). See app.services.private_content. A failure marks the
        run private: content is never shown for want of a successful check."""
        execution = getattr(self, "current_execution", None)
        if execution is None or self._content_private:
            return
        from app.services import private_content
        try:
            self._content_private = await private_content.note_tool_batch(
                self.db, execution.id, self.data_sources, outcomes, self.used_connection_ids)
        except Exception:
            logger.exception("private-content check failed; marking the run private")
            try:
                await self.db.rollback()
                await private_content.mark_private(self.db, execution.id)
                self._content_private = True
            except Exception:
                logger.exception("marking the run private failed")

    async def _record_exposure(self) -> None:
        """Record every agent this run has been given — its working set plus the
        report's pins (a pin's schema reaches the trace via set_report_agents /
        create_agent even when no client could be built for it). Monitoring uses
        it to decide which agent managers may see the run; see
        app.services.folder_monitoring.record_exposed_agents. Best-effort: a
        failure leaves the run unattributed, which hides it from scoped managers."""
        execution = getattr(self, "current_execution", None)
        if execution is None:
            return
        try:
            ids = [d.id for d in (self.data_sources or [])]
            if self.report is not None:
                ids += [d.id for d in (getattr(self.report, "data_sources", None) or [])]
            from app.services.folder_monitoring import record_exposed_agents
            await record_exposed_agents(self.db, execution.id, ids)
        except Exception:
            logger.exception("recording run exposure failed")
            try:
                await self.db.rollback()
            except Exception:
                pass

    def _extend_pii_agent_scope(self, data_sources) -> None:
        """Add agents to this run's PII agent scope (in place: the list is
        shared with the usage attribution every LLM call reads)."""
        scope = getattr(self, "_pii_agent_scope", None)
        if scope is None:
            return
        for ds in data_sources or []:
            ds_id = ds if isinstance(ds, str) else str(getattr(ds, "id", "") or "")
            if ds_id and ds_id not in scope:
                scope.append(ds_id)

    async def _ensure_clients_for_attached(self) -> None:
        """Build query clients for agents attached AFTER run start (approved
        set_report_agents expansion) — without this create_data against the new
        agent silently fails, since clients are constructed at init."""
        if not self.report:
            return
        try:
            from app.services.data_source_service import DataSourceService
            from app.ai.tools.implementations.agent_focus_common import construct_agent_clients
            svc = DataSourceService()
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            known = {str(d.id) for d in (self.data_sources or [])}
            for ds in (self.report.data_sources or []):
                if str(ds.id) in known or not DataSourceService.is_execution_live(ds):
                    continue
                try:
                    # Per connection, as at run start (prepare_run_agents).
                    from app.ai.tools.implementations.agent_focus_common import run_agents_context
                    built = await construct_agent_clients(
                        svc, self.db, ds, user, where="mid-run",
                        run_agents=run_agents_context([*(self.data_sources or []), ds], self.report))
                    # An agent with no connection builds no client and is
                    # attached all the same (construct_agent_clients raised
                    # if this user may not use it).
                    if built or not (getattr(ds, "connections", None) or []):
                        self.clients.update(built or {})
                        self.data_sources.append(ds)
                        self._extend_pii_agent_scope([ds])
                        await self._record_exposure()
                        self._mlog(f"mid-run client built for {ds.name}")
                except Exception:
                    logger.exception("mid-run client construction failed for %s", getattr(ds, "name", "?"))
        except Exception:
            logger.exception("_ensure_clients_for_attached failed")

    # Tools whose successful use proves an agent's relevance. Data tools carry
    # their targets in tables_by_source; file tools mark the resolved agent in
    # used_agent_ids (see _file_tool_common.mark_agent_used).
    _FOCUS_ON_USE_TOOLS = (
        "create_data", "inspect_data",
        "list_files", "search_files", "read_file", "grep_files",
    )

    def _question_agent_pool(self) -> list:
        """Agents a tool call may name: the run's working set plus the report's
        attachments (set_report_agents can attach one mid-run)."""
        pool = list(self.data_sources or [])
        try:
            if self.report is not None:
                pool += list(getattr(self.report, "data_sources", None) or [])
        except Exception:
            pass
        return pool

    @staticmethod
    def _stamp_agent_name(value: str):
        """Set agent.name on the ambient LLM identity; returns the reset token."""
        from dataclasses import replace as _dc_replace
        current = get_llm_identity()
        if current is None:
            return set_llm_identity(IdentityContext(agent_name=value)) if value else None
        return set_llm_identity(_dc_replace(current, agent_name=value))

    def _note_question_agents(self, outcomes) -> None:
        """Fold the agents a finished tool batch used into the question's
        agent.name header value. Identity headers resolve per request, so
        re-stamping the ambient identity reaches every later LLM call."""
        qa = getattr(self, "_question_agents", None)
        if qa is None:
            return
        try:
            pool = self._question_agent_pool()
            changed = False
            for o in outcomes or []:
                if o.get("skipped"):
                    continue
                changed |= qa.add_tool(o.get("tool_name"), o.get("tool_input"), pool, o.get("tool_output"))
            # File tools resolve their agent while running and record it here.
            changed |= qa.add(sorted(self.used_agent_ids or ()), pool)
            if not changed:
                return
            self._stamp_agent_name(qa.value())
            self._mlog(f"agent_name header={qa.value()!r}")
        except Exception:
            logger.warning("[headers] failed to update agent.name after tool batch", exc_info=True)

    async def _persist_focus_on_use(self, tool_name: str, tool_input, observation) -> None:
        """Commit the report's focus to the agent(s) a tool actually used —
        the moment of proven relevance — so focus is a side-effect of use,
        never a step the model must remember (steps that can't be done in the
        wrong order are the only steps models never get wrong).

        Respects explicit intent: an existing focus set by the user or
        set_report_agents is never touched. A focus set by THIS mechanism may
        grow as more agents get used in the same run (multi-source scans)."""
        if tool_name not in self._FOCUS_ON_USE_TOOLS or not self.report:
            return
        explicit = [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
        if explicit and not getattr(self, "_focus_set_by_use", False):
            return
        if isinstance(observation, dict) and (observation.get("error") or observation.get("success") is False):
            return
        used: list[str] = []
        try:
            tbs = (tool_input or {}).get("tables_by_source") if isinstance(tool_input, dict) else None
            for entry in tbs or []:
                did = entry.get("data_source_id") if isinstance(entry, dict) else None
                if did and not str(did).startswith("builtin:"):
                    used.append(str(did))
        except Exception:
            used = []
        # File tools (and untargeted data calls): agents the resolvers marked
        # as actually operated on this run.
        if not used:
            used = sorted(getattr(self, "used_agent_ids", ()) or ())
        if not used:
            # No per-source targeting on the call: fall back to the run's
            # working set when it is small and unambiguous.
            loaded = sorted(getattr(self, "loaded_agent_ids", ()) or ())
            if 0 < len(loaded) <= 2:
                used = list(loaded)
        if not used:
            return
        valid = {str(d.id) for d in (self.data_sources or [])}
        merged = [u for u in dict.fromkeys(explicit + used) if u in valid]
        if not merged or merged == explicit:
            return
        try:
            self.report.focused_data_source_ids = merged
            self.db.add(self.report)
            await self.db.commit()
            self._focus_set_by_use = True
        except Exception:
            logger.exception("focus-on-use: commit failed")
            try:
                await self.db.rollback()
            except Exception:
                pass
            return
        # Outside the try on purpose: this block guards the commit, and anything
        # raised by the success log would otherwise be reported as the commit
        # having failed — which is exactly what happened while `_mlog` was an
        # out-of-scope name here.
        self._mlog(f"focus_on_use persisted={merged} via {tool_name}")

    def _resolve_instruction_scope_ids(self) -> Optional[List[str]]:
        """Data-source scope for the standing <instructions> block.

        Mirrors the agent roster/focus policy (``decide_focus_mode``) so a report
        attached to many agents does not force-load every agent's always-on
        instructions before any of those agents is in play. The instruction
        builder always keeps GLOBAL (no-agent) instructions regardless of scope;
        this only bounds the agent-attached ones:

          - Few agents (roster "all" mode): full attached scope (unchanged).
          - Many agents / explicit focus ("pick"/"focus"): globals + the focused
            and run-loaded agents only. An empty list scopes to globals alone —
            i.e. nothing agent-specific loads until an agent is picked (an agent's
            always-on rules then ride in with its schema).

        Returns the list of data-source ids to scope to. Falls back to the full
        attached scope on any error (never widens beyond attached agents).
        """
        try:
            from app.ai.context.agent_roster import decide_focus_mode

            # Roster = attached agents, merged the same way _render_schemas_with_roster
            # does (self.data_sources may miss an agent attached mid-run).
            roster_sources = list(self.data_sources or [])
            known = {str(d.id) for d in roster_sources}
            if self.report:
                for ds in (getattr(self.report, "data_sources", None) or []):
                    if str(ds.id) not in known:
                        roster_sources.append(ds)
                        known.add(str(ds.id))
            # Connectors are never focused/picked, so their instructions always
            # apply while they are in the run; the focus policy covers agents.
            connector_ids = self._connector_ids()
            roster_ids = {str(d.id) for d in roster_sources} - connector_ids
            full_scope = sorted(roster_ids | connector_ids)

            explicit = (
                [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
                if self.report else []
            )
            if getattr(self.report, "agent_folder_id", None):
                if len(roster_ids) == 1:
                    explicit = list(roster_ids)
                focus_ids, mode = decide_focus_mode(roster_ids, explicit, len(roster_ids), threshold=1)
            else:
                focus_ids, mode = decide_focus_mode(roster_ids, explicit, len(roster_ids))
            if mode == "all":
                return full_scope
            loaded = {str(x) for x in (getattr(self, "loaded_agent_ids", ()) or ())}
            return sorted(((set(focus_ids) | loaded) & roster_ids) | connector_ids)
        except Exception:
            logger.exception("instruction scope resolve failed; using full attached scope")
            return [str(d.id) for d in (self.data_sources or [])] or ([] if getattr(self.report, "agent_folder_id", None) else None)

    def _connector_ids(self) -> set:
        """Ids of the run's connectors (each person's own accounts/tools — see
        app/services/data_source_kind.py). They are never part of the agent
        roster/focus/Auto pick; they render in their own <connectors> block."""
        from app.services.data_source_kind import is_connector
        out = set()
        pool = list(self.data_sources or [])
        if self.report is not None:
            pool += list(getattr(self.report, "data_sources", None) or [])
        for ds in pool:
            try:
                if is_connector(ds):
                    out.add(str(ds.id))
            except Exception:
                logger.warning("[agent] connector check failed for %r", getattr(ds, "id", None), exc_info=True)
        return out

    async def _signin_required_agents(self) -> list:
        """Agents and connectors in this run's scope the user must sign in to.

        ``user_required`` auth with no personal credentials and no service
        account fallback: construct_clients 403s for them, so they carry no
        client and never reach the schema or the <connectors> block. The scope
        is the run's working set plus, for a folder-scoped report, the folder's
        agents that resolve_run_agents left out for the same reason (see
        agent_focus_common.signin_scope_agents). Resolved once per run: signing
        in happens between turns, and the next turn is a new run.
        """
        if self._signin_required is not None:
            return self._signin_required
        self._signin_required = []
        try:
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            if user is None or self.report is None:
                return self._signin_required
            from app.ai.tools.implementations.agent_focus_common import signin_required_ids, signin_scope_agents
            candidates = await signin_scope_agents(
                self.db, self.organization, user, self.report,
                working_set=list(getattr(self, "_signin_candidates", None) or []),
            )
            candidates = [
                ds for ds in candidates
                if any(
                    (getattr(c, "auth_policy", None) or "system_only") == "user_required"
                    for c in (getattr(ds, "connections", None) or [])
                )
            ]
            if not candidates:
                return self._signin_required
            ids = await signin_required_ids(self.db, candidates, user)
            self._signin_required = [ds for ds in candidates if str(ds.id) in ids]
        except Exception:
            logger.exception("[agent] sign-in-required resolution failed")
            self._signin_required = []
        return self._signin_required

    async def _get_run_secrets(self):
        """The secrets this run's person may use (app/ai/secrets.py), read once
        per run on a short session of its own."""
        cached = getattr(self, "_run_secrets", None)
        if cached is not None:
            return cached
        from app.ai.secrets import load_run_secrets
        user = getattr(self.head_completion, "user", None) if self.head_completion else None
        self._run_secrets = await load_run_secrets(self._session_maker, self.organization, user, self.report)
        return self._run_secrets

    async def _signin_required_block(self) -> tuple:
        """``(ids, xml)`` for the planner's <agents_needing_signin> block."""
        agents = await self._signin_required_agents()
        if not agents:
            return set(), ""
        try:
            from app.ai.context.agent_roster import load_agent_one_liners, render_signin_required_xml
            from app.services.data_source_kind import is_connector
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            one_liners = await load_agent_one_liners(self.db, agents, self.organization, user)
            xml = render_signin_required_xml([
                (str(ds.id), getattr(ds, "name", "") or "", one_liners.get(str(ds.id), ""),
                 "connector" if is_connector(ds) else None)
                for ds in agents
            ])
            return {str(ds.id) for ds in agents}, xml
        except Exception:
            logger.exception("[agent] sign-in-required block render failed")
            return {str(ds.id) for ds in agents}, ""

    async def _unreachable_block(self, skip_ids: set) -> tuple:
        """``(ids, xml)`` for the planner's <agents_unreachable> block: agents
        in the working set whose every connection is flagged unreachable.

        construct_clients builds no client for such a connection, so the agent
        is dropped from the run. A sign-in the user has not done yet comes
        first (``skip_ids``): that one they can fix.
        """
        try:
            from app.ai.tools.implementations.agent_focus_common import (
                agent_is_unreachable, agent_unreachable_since, format_since,
            )
            agents = [
                ds for ds in (getattr(self, "_signin_candidates", None) or [])
                if str(ds.id) not in skip_ids and agent_is_unreachable(ds)
            ]
        except Exception:
            logger.exception("[agent] unreachable-agent resolution failed")
            return set(), ""
        if not agents:
            return set(), ""
        ids = {str(ds.id) for ds in agents}
        try:
            from app.ai.context.agent_roster import load_agent_one_liners, render_unreachable_agents_xml
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            one_liners = await load_agent_one_liners(self.db, agents, self.organization, user)
            xml = render_unreachable_agents_xml([
                (str(ds.id), getattr(ds, "name", "") or "", one_liners.get(str(ds.id), ""),
                 format_since(agent_unreachable_since(ds)))
                for ds in agents
            ])
            return ids, xml
        except Exception:
            logger.exception("[agent] unreachable-agent block render failed")
            return ids, ""

    async def _render_schemas_with_roster(self, schemas_ctx):
        """Agents (roster/focus policy) + the run's connectors, followed by
        the agents this run could not load: the ones this user must sign in
        to, and the ones whose connection is unreachable."""
        signin_ids, signin_xml = await self._signin_required_block()
        unreachable_ids, unreachable_xml = await self._unreachable_block(signin_ids)
        withheld_ids = signin_ids | unreachable_ids
        if withheld_ids and schemas_ctx and getattr(schemas_ctx, "data_sources", None):
            # Never advertise a schema the run cannot query (no client): this
            # matters when EVERY agent failed, where AgentV2.__init__ skips its
            # client filter and the agent would otherwise stay in context.
            import copy as _copy
            schemas_ctx = _copy.copy(schemas_ctx)
            schemas_ctx.data_sources = [s for s in schemas_ctx.data_sources if str(s.info.id) not in withheld_ids]
        excerpt, roster = await self._render_schemas_with_agents_and_connectors(schemas_ctx, withheld_ids)
        for block in (signin_xml, unreachable_xml):
            if block:
                roster = f"{roster}\n{block}" if roster else block
        return excerpt, roster

    async def _render_schemas_with_agents_and_connectors(self, schemas_ctx, signin_ids: set):
        """Agents (roster/focus policy) + the run's connectors.

        Connectors are split out first: the roster, focus and Auto "pick" logic
        only ever see agents, and every connected connector renders, always, as
        a separate ``<connectors>`` block appended after the agents' schemas.
        """
        # Agents needing sign-in stay out of the roster too: it merges in the
        # report's own attachments, which can still hold one.
        signin_ids = set(signin_ids or ())
        connector_ids = self._connector_ids() - signin_ids
        if not schemas_ctx or not getattr(schemas_ctx, "data_sources", None) or not connector_ids:
            return await self._render_agent_schemas_with_roster(schemas_ctx, signin_ids)
        import copy as _copy
        agent_ctx = _copy.copy(schemas_ctx)
        agent_ctx.data_sources = [s for s in schemas_ctx.data_sources if str(s.info.id) not in connector_ids]
        conn_ctx = _copy.copy(schemas_ctx)
        conn_ctx.data_sources = [s for s in schemas_ctx.data_sources if str(s.info.id) in connector_ids]
        excerpt, roster = await self._render_agent_schemas_with_roster(agent_ctx, connector_ids | signin_ids)
        try:
            connectors_xml = conn_ctx.render_connectors(top_k_per_ds=self.top_k_schema, index_limit=INDEX_LIMIT)
        except Exception:
            logger.exception("connectors render failed")
            connectors_xml = ""
        if connectors_xml:
            excerpt = (excerpt + "\n\n" + connectors_xml) if excerpt else connectors_xml
        return excerpt, roster

    async def _append_loaded_agents(self, schemas_ctx, instructions: str) -> Optional[str]:
        """Add the schema of agents that joined this run's working set to the
        conversation, once, after the tool results that loaded them.

        The run-start context block is left untouched: rewriting it would put
        the same schema in context twice for the rest of the run (once there,
        once wherever the model first saw it) and invalidate the cached prompt
        prefix on every load. The appended text is a plain part of the live
        transcript, so budget decay (which acts on tool results) never drops
        it; the next turn starts from the persisted focus and renders these
        agents in its own context block.

        Returns the appended text ("" when no new agent needs schema), or None
        when this run has no transcript to append to — the caller then falls
        back to re-rendering the context block.
        """
        try:
            from app.ai.agents.planner import transcript_bridge
            transcript = getattr(self, "transcript", None)
            if transcript is None or not transcript.turns or not transcript_bridge.enabled(None):
                return None
            if transcript.turns[-1].role != "user":
                return None
            focus = {str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])} if self.report else set()
            in_play = focus | {str(x) for x in (getattr(self, "loaded_agent_ids", ()) or ())}
            pool = {str(d.id): d for d in list(self.data_sources or []) + list(
                (getattr(self.report, "data_sources", None) or []) if self.report else [])}
            rendered = getattr(self, "_schema_rendered_ids", None)
            if rendered is None:
                return None
            from app.services.data_source_kind import is_connector
            new_ids = [i for i in sorted(in_play) if i not in rendered and i in pool and not is_connector(pool[i])]
            if not new_ids:
                return ""
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            from app.ai.tools.implementations.agent_focus_common import render_loaded_agents
            body = await render_loaded_agents(
                self.db, self.organization, self.report, user, [pool[i] for i in new_ids],
                schemas_ctx=schemas_ctx, context_hub=self.context_hub,
                top_k=self.top_k_schema, index_limit=INDEX_LIMIT, known_text=instructions or "",
            )
            if not body:
                return None
            from xml.sax.saxutils import quoteattr
            names = ", ".join(getattr(pool[i], "name", "") or i for i in new_ids)
            text = (
                f'<loaded_agents names={quoteattr(names)}>\n'
                "Schema of the agent(s) loaded at the previous step. Use these tables/tools "
                "directly for data work; they stay available for the rest of this run.\n"
                f"{body}\n</loaded_agents>"
            )
            from app.ai.context.parts import TextPart
            transcript.turns[-1].parts.append(TextPart(text=text))
            self._schema_rendered_ids = set(rendered) | set(new_ids)
            return text
        except Exception:
            logger.exception("append loaded agents failed; re-rendering the context block")
            return None

    async def _render_agent_schemas_with_roster(self, schemas_ctx, exclude_ids: set):
        """Render the schema block, applying the agent roster/focus policy.

        Returns ``(schemas_excerpt, agents_roster)``:
          - Few agents attached (≤ threshold) and no explicit focus → render
            every agent's full schema; ``agents_roster`` is None. Identical to
            the pre-focus behavior.
          - Many agents (or an explicit ``report.focused_data_source_ids``) →
            render full schema ONLY for the focused subset, and return a thin
            ``<available_agents>`` roster listing every attached agent so the
            model still knows what exists and can pull others in via
            search_agents.

        Focus is re-resolved every planner turn so a mid-run set_report_agents
        call takes effect on the next iteration.
        """
        def _plain():
            try:
                return schemas_ctx.render_combined(top_k_per_ds=self.top_k_schema, index_limit=INDEX_LIMIT) if schemas_ctx else ""
            except Exception:
                return schemas_ctx.render() if schemas_ctx else ""

        if not schemas_ctx or not getattr(schemas_ctx, "data_sources", None):
            return _plain(), None

        try:
            import copy as _copy
            from app.ai.context.agent_roster import build_focus_and_roster
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            report_focus = list(getattr(self.report, "focused_data_source_ids", None) or []) if self.report else []

            # Roster over the CURRENT report agents: set_report_agents may have
            # attached one mid-run that the init-time self.data_sources missed.
            _roster_sources = [d for d in (self.data_sources or []) if str(d.id) not in exclude_ids]
            _known = {str(d.id) for d in _roster_sources} | set(exclude_ids)
            for _ds in (getattr(self.report, "data_sources", None) or []) if self.report else []:
                if str(_ds.id) not in _known:
                    _roster_sources.append(_ds)
                    _known.add(str(_ds.id))
            # Org-configurable roster size (full lines; the rest go names-only
            # into <more_agents>). Clamped defensively; falls back to 10.
            try:
                _rtk = int(getattr(self.organization_settings.get_config("agent_roster_top_k"), "value", 10) or 10)
            except Exception:
                _rtk = 10
            _rtk = max(1, min(100, _rtk))
            _loaded = {str(x) for x in (getattr(self, "loaded_agent_ids", ()) or ())}
            folder_scope = getattr(self.report, "agent_folder_id", None)
            if folder_scope and len(_roster_sources) == 1:
                report_focus = [str(_roster_sources[0].id)]
            focus_ids, roster_xml, _mode = await build_focus_and_roster(
                self.db,
                self.organization,
                user,
                _roster_sources,
                schemas_ctx.data_sources,
                report_focus,
                top_k=_rtk,
                loaded_ids=list(_loaded),
                **({"threshold": 1} if folder_scope else {}),
            )
            if folder_scope and roster_xml:
                from app.ai.context.agent_roster import FOLDER_ROUTING_GUIDANCE
                roster_xml += "\n<folder_routing>" + FOLDER_ROUTING_GUIDANCE + "</folder_routing>"
            # Cached schemas can be shared across users. Add visible paths on
            # private copies only, after resolving this reader's permissions.
            from app.services.folder_service import visible_agent_paths
            paths = await visible_agent_paths(self.db, self.organization, user, _roster_sources)
            if paths:
                schemas_ctx = schemas_ctx.model_copy(update={"data_sources": [
                    section.model_copy(update={"info": section.info.model_copy(update={"folder_path": paths[str(section.info.id)]})})
                    if str(section.info.id) in paths else section for section in schemas_ctx.data_sources
                ]})
            if _mode == "all":
                # Few agents attached (manual selection or small Auto scope):
                # full schema as always. A manual selection is a hard scope —
                # other accessible agents are deliberately NOT surfaced.
                return _plain(), None
            if _mode == "pick" and not _loaded:
                # Many agents, nothing picked or loaded yet: roster only — the
                # model must search/set before data work.
                return "", roster_xml
            # Render the union: persisted focus + this run's working set (agents
            # a search already surfaced) — search results never decay mid-run.
            focus_set = {str(x) for x in (focus_ids or [])} | _loaded
            # The built-in BOW section (Agent Lists, training history) is not an
            # agent and is never in the roster, so focus would always drop it —
            # leaving the submit_* tools with no way to read their lists back.
            from app.schemas.bow_source_schema import SOURCE_ID as _BOW_ID
            sections = [s for s in schemas_ctx.data_sources
                        if str(s.info.id) in focus_set or str(s.info.id) == _BOW_ID]
            # Focused agents attached AFTER the run-start schema cache was
            # primed have no cached section — build theirs fresh.
            missing = focus_set - {str(s.info.id) for s in sections}
            if missing:
                try:
                    from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
                    fresh = await SchemaContextBuilder(
                        self.db,
                        [d for d in _roster_sources if str(d.id) in missing],
                        self.organization,
                        self.report,
                        user=user,
                    ).build(with_stats=True, data_source_ids=list(missing))
                    sections = sections + list(fresh.data_sources)
                except Exception:
                    logger.exception("fresh schema build for newly focused agents failed")
            focused_ctx = _copy.copy(schemas_ctx)
            focused_ctx.data_sources = sections
            try:
                schemas_excerpt = focused_ctx.render_combined(top_k_per_ds=self.top_k_schema, index_limit=INDEX_LIMIT)
            except Exception:
                schemas_excerpt = focused_ctx.render()
            return schemas_excerpt, roster_xml
        except Exception:
            logger.exception("agent roster/focus rendering failed; falling back to full schema")
            return _plain(), None

    async def _build_available_steps_context(self) -> str:
        """Render this report's loadable steps for the planner prompt.

        Mirrors the coder's <available_steps> so the planner knows create_data
        can reuse prior results via load_step instead of re-deriving them.

        This is the sole feeder of ``available_steps_context``; when it returns
        "" (load_step disabled, or no recent steps) the planner's
        <reuse_guidance> block auto-drops too (see prompt_builder_v3.py:512).
        """
        if not self.report:
            return ""
        try:
            from app.ai.code_execution.loadables import LoadablesResolver, load_step_settings
            _ls_enabled, _ls_max_age = load_step_settings(self.organization_settings)
            resolver = LoadablesResolver(
                self.db,
                self.organization,
                self.report,
                getattr(self.head_completion, 'user', None) if self.head_completion else None,
                enable_load_step=_ls_enabled,
                step_max_age_seconds=_ls_max_age,
            )
            section = await resolver.list_for_discovery()
            return section.render() if section else ""
        except Exception:
            return ""

    async def _get_active_artifact(self) -> Optional[dict]:
        """Get the most recent artifact for the current report, enriched with
        visualization-level state so the planner treats it as the starting
        material for the next turn (not a stale label)."""
        if not self.report:
            return None
        try:
            from app.models.artifact import Artifact, ArtifactVersion
            from app.models.query import Query
            from app.models.visualization import Visualization
            _report_id = getattr(self, "report_id", None) or (str(self.report.id) if self.report else None)

            def _candidates():
                return (
                    select(ArtifactVersion)
                    .options(lazyload("*"))
                    # Mode lives on the parent Artifact — explicit join on this
                    # hot path (runs before every planner turn).
                    .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                    .where(
                        ArtifactVersion.report_id == str(_report_id),
                        ArtifactVersion.status == "completed",
                        # Docs (mode='doc') must never occupy the active-artifact slot:
                        # dashboard continuity rules and edit_artifact routing bind to it.
                        Artifact.mode.in_(("page", "slides")),
                    )
                )

            result = await self.db.execute(_candidates().order_by(ArtifactVersion.created_at.desc()).limit(1))
            artifact = result.scalar_one_or_none()
            if not artifact:
                return None
            newest = artifact
            # The version open in the editor is what the next edit builds on
            # (collab01) -- until this turn saves one: from then on the
            # newest is this turn's own work.
            open_version = self._open_artifact_version_id()
            if open_version and open_version != str(newest.id) and not self._saved_this_turn(newest):
                chosen = (await self.db.execute(
                    _candidates().where(ArtifactVersion.id == open_version).limit(1))).scalar_one_or_none()
                if chosen is not None:
                    artifact = chosen
            newer_version = None
            if artifact is not newest:
                from app.ai.tools.implementations.edit_artifact import latest_version_in_conversation
                latest_same = await latest_version_in_conversation(self.db, artifact)
                if latest_same and latest_same > artifact.version:
                    newer_version = latest_same

            viz_ids = []
            if isinstance(artifact.content, dict):
                raw_ids = artifact.content.get("visualization_ids") or []
                viz_ids = [str(v) for v in raw_ids if v]

            visualizations = []
            if viz_ids:
                viz_rows = await self.db.execute(
                    select(Visualization)
                    .options(
                        lazyload("*"),
                        selectinload(Visualization.query).options(
                            lazyload("*"),
                            selectinload(Query.default_step).options(lazyload("*")),
                            selectinload(Query.steps).options(lazyload("*")),
                        ),
                    )
                    .where(Visualization.id.in_(viz_ids))
                )
                viz_by_id = {str(v.id): v for v in viz_rows.scalars().all()}
                for vid in viz_ids:
                    viz = viz_by_id.get(vid)
                    if not viz:
                        continue
                    step = None
                    try:
                        q = viz.query
                        step = q.default_step if q and q.default_step else (q.steps[-1] if q and q.steps else None)
                    except Exception:
                        step = None

                    columns = []
                    row_count = None
                    step_type = None
                    if step is not None:
                        step_type = step.type
                        data_model = step.data_model if isinstance(step.data_model, dict) else None
                        if data_model:
                            cols = data_model.get("columns") or []
                            columns = [c.get("name") for c in cols if isinstance(c, dict) and c.get("name")]
                        data_payload = step.data if isinstance(step.data, dict) else None
                        if data_payload:
                            rows = data_payload.get("rows")
                            if isinstance(rows, list):
                                row_count = len(rows)
                            if not columns:
                                data_cols = data_payload.get("columns") or []
                                columns = [
                                    c.get("field") or c.get("name")
                                    for c in data_cols
                                    if isinstance(c, dict) and (c.get("field") or c.get("name"))
                                ]

                    visualizations.append({
                        "viz_id": vid,
                        "viz_title": viz.title or "",
                        "step_type": step_type,
                        "row_count": row_count,
                        "columns": columns,
                    })

            code = artifact.content.get("code") if isinstance(artifact.content, dict) else None
            if code and artifact.mode == "page":
                # Shown as edit_artifact matches it (positional viz[N] →
                # vizById), so ops quoted from this context apply verbatim.
                from app.ai.tools.implementations._artifact_refs import migrate_positional_viz_refs
                code, _ = migrate_positional_viz_refs(
                    code, [str(v) for v in artifact.content.get("visualization_ids") or []]
                )

            return {
                "artifact_id": str(artifact.id),
                "title": artifact.title,
                "mode": artifact.mode,
                "version": artifact.version,
                "ui_version": (artifact.content or {}).get("ui_version"),
                # Open in the editor although a newer version exists: build on
                # this one (edit_artifact allows it).
                "newer_version": newer_version,
                "generation_prompt": artifact.generation_prompt,
                "visualizations": visualizations,
                # The current source: the planner authors artifact code itself
                # (create_artifact.code / edit_artifact ops), so the code
                # IS the working context. Rendering caps it; oversize falls
                # back to read_artifact.
                "code": code,
                # A dashboard several people edit (collab01): its notes, and
                # the summary this conversation started from -- structure
                # and history only, never another person's rows.
                "collaboration": await self._dashboard_collaboration(str(artifact.artifact_id)),
            }
        except Exception:
            logger.exception("_get_active_artifact failed")
            return None

    def _open_artifact_version_id(self) -> Optional[str]:
        head = getattr(self, "head_completion", None)
        prompt = (getattr(head, "prompt", None) or {}) if head else {}
        value = prompt.get("artifact_version_id") if isinstance(prompt, dict) else None
        return str(value) if value else None

    def _saved_this_turn(self, version) -> bool:
        """Whether `version` was saved after this turn's question was asked."""
        asked = getattr(self.head_completion, "created_at", None) if self.head_completion else None
        made = getattr(version, "created_at", None)
        if asked is None or made is None:
            return False
        try:
            return made.replace(tzinfo=None) >= asked.replace(tzinfo=None)
        except Exception:
            return False

    async def _dashboard_collaboration(self, artifact_id: str) -> str:
        try:
            from app.services.dashboard_collab import agent_context

            return await agent_context(self.db, str(self.report_id), artifact_id)
        except Exception:
            logger.debug("dashboard collaboration context unavailable", exc_info=True)
            return ""

    async def _build_scheduled_context(self) -> Optional[dict]:
        """Build scheduled execution context if this completion is from a scheduled prompt."""
        sp_id = getattr(self.head_completion, 'scheduled_prompt_id', None)
        if not sp_id:
            return None
        try:
            from app.models.scheduled_prompt import ScheduledPrompt, describe_schedule
            from sqlalchemy import func as sa_func

            sp = await self.db.get(ScheduledPrompt, sp_id)
            if not sp:
                return None

            past_run_count = await self.db.scalar(
                select(sa_func.count(Completion.id))
                .where(Completion.scheduled_prompt_id == sp_id)
                .where(Completion.id != self.head_completion.id)
            )

            cron_labels = {
                '*/15 * * * *': 'Every 15 minutes',
                '0 * * * *': 'Hourly',
                '0 8 * * *': 'Daily at 8 AM',
                '0 0 * * *': 'Daily at midnight',
                '0 8 * * 1': 'Weekly on Monday at 8 AM',
                '0 0 * * 1': 'Weekly on Monday at midnight',
            }

            return {
                "cron_schedule": sp.cron_schedule,
                "cron_label": (
                    describe_schedule(sp.cron_schedule, sp.run_once_at) if sp.run_once_at
                    else cron_labels.get(sp.cron_schedule, sp.cron_schedule)
                ),
                "total_past_runs": past_run_count or 0,
                "last_run_at": sp.last_run_at.isoformat() if sp.last_run_at else None,
                "created_at": sp.created_at.isoformat() if sp.created_at else None,
            }
        except Exception:
            return None

    async def _load_images_as_input(self) -> list[ImageInput]:
        """Load the images uploaded WITH the current message as vision input.

        Only this turn's uploads. Images from earlier messages are not
        re-attached: this channel lands on the newest user message, so a
        re-sent picture reads as "the user just sent this" and the model
        answers about it as if it were new. Earlier images stay reachable —
        history tags each message with what it carried
        ("[attached: name (image/png, id=…)]") and read_file shows the
        picture again on demand.
        """
        import base64
        import aiofiles

        # Load images that belong to the current completion
        current_cid = str(self.head_completion.id) if self.head_completion else None
        eligible_files = []
        if current_cid and self.image_files and self.db and self.report:
            try:
                # Upload links and Rerun links (prompt.file_ids) alike.
                from app.services.completion_attachments import attached_files_by_completion
                attached = await attached_files_by_completion(self.db, [current_cid], images_only=True)
                current_ids = {str(f.id) for f in attached.get(current_cid, [])}
                eligible_files = [f for f in self.image_files if str(f.id) in current_ids]
            except Exception as e:
                logger.warning(f"Failed to filter images by completion, attaching none: {e}")
                eligible_files = []

        images: list[ImageInput] = []
        for f in eligible_files:
            try:
                file_path = getattr(f, 'path', None)
                if not file_path:
                    continue
                from app.services import storage
                await storage.aensure_local(file_path)
                async with aiofiles.open(file_path, 'rb') as file:
                    content = await file.read()
                data = base64.b64encode(content).decode('utf-8')
                media_type = getattr(f, 'content_type', 'image/png') or 'image/png'
                # Oversized uploads (a phone photo, a raw scan) are shrunk to
                # provider per-image limits here, once, so every later planner
                # call that re-attaches them stays under the cap.
                img = normalize_image_input(
                    ImageInput(data=data, media_type=media_type, source_type='base64')
                )
                images.append(img)
            except Exception as e:
                logger.warning(f"Failed to load image file {getattr(f, 'id', 'unknown')}: {e}")
        return images

    def _collect_vision_images(self, observation, loop_index: int) -> list[ImageInput]:
        """Vision blocks for this planner call: any image the current
        observation carries, plus earlier steps' images while the newest
        _MAX_RETAINED_IMAGES still hold them (whole steps, newest first, the
        newest step always kept — transcript.retained_prefix).

        The images are moved OFF the observation (replaced with the
        `images_provided_as_vision` marker) so the base64 never reaches the
        JSON-serialized prompt text — same as before — but they survive here
        long enough for the model to compare a picture against whatever it
        fetched next.
        """
        if isinstance(observation, dict) and observation.get("images"):
            fresh = [
                ImageInput(
                    data=img["data"],
                    media_type=img.get("media_type", "image/png"),
                    source_type=img.get("source_type", "base64"),
                )
                for img in observation["images"]
                if isinstance(img, dict) and img.get("data")
            ]
            del observation["images"]
            observation["images_provided_as_vision"] = True
            if fresh:
                self._recent_vision_images.append(
                    {"loop_index": loop_index, "images": fresh}
                )

        newest_first = list(reversed(self._recent_vision_images))
        keep = _retained_prefix([len(e["images"]) for e in newest_first], protected=1)
        self._recent_vision_images = list(reversed(newest_first[:keep]))
        return [img for entry in self._recent_vision_images for img in entry["images"]]

    def _planner_images(self, planner_input, user_images: list, tool_images: list) -> Optional[list]:
        """The side-channel images (``planner_input.images``) for one request.

        One channel per image. When the request renders the native transcript
        (PlannerV3 with the transcript path on), tool images already ride the
        transcript's own tool results, bounded by Transcript's retention —
        adding them here too sent the last steps' pages twice per request. The
        legacy planner / non-transcript prompt have no other channel, so they
        keep both. User uploads reach the prompt builder through this field;
        on the transcript path it anchors them to the original ask and clears
        the provider side channel so they cannot move to the latest result.
        """
        rides_transcript = False
        limit = _agent_image_limit(self)
        if tool_images or limit is not None:
            try:
                from app.ai.agents.planner import transcript_bridge
                rides_transcript = (
                    isinstance(self.planner, PlannerV3)
                    and transcript_bridge.enabled(planner_input)
                )
            except Exception:
                rides_transcript = False
        user = list(user_images or [])
        tools = [] if rides_transcript else list(tool_images or [])
        if limit is not None and not rides_transcript and len(user) + len(tools) > limit:
            # Legacy channel: same rule as Transcript.apply_image_cap (the
            # transcript path applies it in the prompt builder).
            user, tools = _cap_legacy_images(
                getattr(self, "_recent_vision_images", None) or [], planner_input, user, tools, limit
            )
        images = user + tools
        return images or None

    async def estimate_prompt_tokens(self) -> dict:
        """Approximate the total planner prompt tokens without executing tools."""
        try:
            # Match the real run's instruction scope so the estimate reflects the
            # roster-focused <instructions> block, not every agent's rules.
            try:
                if getattr(self.context_hub, "instruction_builder", None) is not None:
                    self.context_hub.instruction_builder.data_source_ids = (
                        self._resolve_instruction_scope_ids()
                    )
            except Exception:
                logger.exception("estimate instruction scope failed; leaving full scope")
            await self.context_hub.prime_static()
            await self.context_hub.refresh_warm()
            try:
                await self.context_hub.build_context()
            except Exception as e:
                logger.warning(f"Failed to build context during token estimation: {e}", exc_info=True)
            prompt_text = await self._build_planner_prompt_text()
            prompt_tokens = count_tokens(prompt_text, getattr(self.model, "model_id", None))
            # The rendered text leaves out what the provider also counts — the
            # tool catalog above all, tens of thousands of tokens. The usage
            # bar must agree with the governor and the provider, so apply the
            # report's calibrated token anchor when one exists.
            try:
                pi = getattr(self, "_last_estimate_planner_input", None)
                if pi is not None and self.report is not None:
                    from app.services.context_compaction_service import ContextCompactionService
                    state = await ContextCompactionService.get_state(self.db, str(self.report_id))
                    offset = ContextCompactionService.anchor_offset(state)
                    if offset is not None:
                        measured = TokenAnchor(offset=offset, known=True).measure(
                            estimate_planner_input_tokens(pi)
                        )
                        prompt_tokens = max(prompt_tokens, measured)
            except Exception:
                logger.debug("estimate anchor calibration skipped", exc_info=True)

            model_limit = getattr(self.model, "context_window_tokens", None)
            remaining_tokens = None
            if model_limit is not None:
                remaining_tokens = max(model_limit - prompt_tokens, 0)

            return {
                "prompt_tokens": prompt_tokens,
                "model_limit": model_limit,
                "remaining_tokens": remaining_tokens,
            }
        finally:
            try:
                websocket_manager.remove_handler(self._handle_completion_update)
            except Exception as e:
                logger.debug(f"Failed to remove websocket handler during cleanup: {e}")

    async def _resolve_file_references(self):
        """Materialize this report's pinned connector file references (A3) into
        fresh, per-user session files for the current turn, appended to
        analysis_files. The reference is durable; the bytes are fetched under the
        current user each run (never cached) — fresh + per-user-correct."""
        if not (self.db and self.report):
            return
        from sqlalchemy import select
        from app.models.file_reference import FileReference
        from app.models.user import User
        from app.services.file_reference_service import ensure_materialized

        refs = (await self.db.execute(
            select(FileReference).where(FileReference.report_id == str(self.report_id))
        )).scalars().all()
        if not refs:
            return
        uid = getattr(self.head_completion, "user_id", None)
        user = await self.db.get(User, uid) if uid else None
        for ref in refs:
            try:
                f = await ensure_materialized(self.db, ref, user, self.report, self.organization)
                if f and all(getattr(x, "id", None) != f.id for x in self.analysis_files):
                    self.analysis_files.append(f)
            except Exception as e:
                logger.warning(f"_resolve_file_references: ref {getattr(ref, 'id', '?')} failed: {e}")

    def _llm_judgement_enabled(self) -> bool:
        """Whether the background Judge scoring may run for this completion.

        Requires the org setting, a regular chat report, and a small-default
        model distinct from the regular default — self.small_model is resolved
        with a fallback to the regular default, and provider creation often
        flags one model as both defaults, so the flags on the resolved model
        are what tell a separate small model apart from either case. (Eval
        runs use the laxer eval_judge_model_allowed gate instead — this one
        guards every live chat completion.)
        """
        if getattr(self, "_is_sub_agent", False):
            return False
        setting = self.organization_settings.get_config("enable_llm_judgement")
        return (
            bool(setting and setting.value)
            and self.report_type == 'regular'
            and judge_model_allowed(self.small_model)
        )

    async def _run_early_scoring_background(self, planner_input: PlannerInput):
        """Run instructions/context scoring in a fresh DB session to avoid concurrency conflicts."""
        try:
            # Score once, up-front. The Judge LLM call is expensive and must NOT
            # sit inside the DB retry loop below — a locked-SQLite write should
            # only retry the write, never re-run the model.
            if self._llm_judgement_enabled():
                judge = Judge(
                    # Must be small_model, not self.model: _llm_judgement_enabled()
                    # gates on judge_model_allowed(self.small_model), whose whole
                    # point is that background scoring of live chat never gets
                    # billed to the org's big default. self.model is also mutated
                    # by _apply_effective_model() on routing escalation/fallback,
                    # which would make the judge's model vary per run.
                    model=self.small_model,
                    organization_settings=self.organization_settings,
                    usage_session_maker=async_session_maker,
                    # No usage_context: Judge runs in a worker thread; routing the
                    # sync quota check through run_blocking() would contend for the
                    # context's asyncio.Lock across event loops. See note above.
                )
                instructions_score, context_score, ic_reasoning = await judge.score_instructions_and_context_from_planner_input(planner_input)
            else:
                instructions_score = 3
                context_score = 3
                ic_reasoning = ""
        except Exception as e:
            logger.warning(f"Failed to score instructions/context in background: {e}", exc_info=True)
            return

        await self._persist_completion_score_with_retry(
            label="early scoring",
            persist=lambda session, completion: self.project_manager.update_completion_scores(
                session, completion, instructions_score, context_score, reasoning=ic_reasoning
            ),
        )

    async def _run_late_scoring_background(self, messages_context: str, observation_data: dict):
        """Run response scoring in a fresh DB session to avoid concurrency conflicts."""
        try:
            # Score once, up-front — keep the Judge LLM call out of the DB retry
            # loop so a locked-SQLite write never triggers a redundant model call.
            if self._llm_judgement_enabled():
                judge = Judge(
                    # small_model, not self.model — see note in early scoring.
                    model=self.small_model,
                    organization_settings=self.organization_settings,
                    usage_session_maker=async_session_maker,
                    # No usage_context: see note above (cross-loop _cache_lock).
                )
                original_prompt = self.head_completion.prompt.get("content", "") if getattr(self.head_completion, "prompt", None) else ""
                verdict = await judge.judge_response(original_prompt, messages_context, observation_data=observation_data)
                response_score, response_reasoning = verdict["response_score"], verdict["reasoning"]
                answered = verdict.get("answered")
            else:
                response_score = 3
                response_reasoning = ""
                answered = None
        except Exception as e:
            logger.warning(f"Failed to score response quality in background: {e}", exc_info=True)
            return

        await self._persist_completion_score_with_retry(
            label="late scoring",
            persist=lambda session, completion: self.project_manager.update_completion_response_score(
                session, completion, response_score, reasoning=response_reasoning, answered=answered
            ),
        )

    async def _persist_completion_score_with_retry(self, label: str, persist):
        """Persist a score to the head completion, retrying only on SQLite lock.

        The LLM scoring is done by the caller before this runs; this helper owns
        the fresh DB session and the locked-database backoff so a contended write
        never re-runs the model. `persist(session, completion)` performs the write.
        """
        import asyncio as _asyncio
        _max_attempts = 4
        for _attempt in range(_max_attempts):
            try:
                SessionLocal = self._session_maker
                async with SessionLocal() as session:
                    # Re-fetch completion to avoid using objects from another session
                    completion = await session.get(Completion, str(self.head_completion.id))
                    if completion is not None:
                        await persist(session, completion)
                return  # success (also returns when completion is gone)
            except Exception as e:
                _is_locked = "database is locked" in str(e).lower()
                if _is_locked and _attempt < _max_attempts - 1:
                    _backoff = 2 ** _attempt  # 1s, 2s, 4s
                    logger.warning(f"SQLite locked in {label} (attempt {_attempt + 1}), retrying in {_backoff}s")
                    await _asyncio.sleep(_backoff)
                    continue
                logger.warning(f"Failed to persist {label} result in background: {e}", exc_info=True)
                return

    async def _run_knowledge_harness(self, conditions: list, session_maturity: Optional[str] = None):
        """Run the Knowledge Harness sub-loop after the main analysis completes.

        This is the agentic replacement for _stream_suggestions_inline. It spins up
        a small planner sub-loop in mode="knowledge" with access to:
        - search_instructions (research existing instructions)
        - describe_tables / inspect_data (verify a fact, sparingly)
        - create_instruction / edit_instruction (capture learnings)

        All instructions land in a draft AI build that is submitted for review
        (matches the existing _stream_suggestions_inline semantics).
        """
        from app.ai.agents.suggest_instructions.trigger import TriggerCondition

        # Budget: 1 search + up to 2 verify (inspect_data/describe_tables) + up to
        # 2 create/edit + 1 exit. Deliberately tight: a session should yield a
        # small number of robust, generalizable instructions — not a long tail
        # of micro-rules (see docs/feedback-loops/instruction-overfitting.md).
        # Production-grade sessions (every attached agent reliability "ok") get
        # half the budget — their instruction set is presumed near-complete, so
        # the harness verifies + edits rather than exploring.
        MAX_KNOWLEDGE_HARNESS_STEPS = 3 if session_maturity == "ok" else 6

        # Skip if training mode (training mode finalizes its own build via _finalize_training_build)
        if self.mode == "training":
            return
        if not conditions:
            return

        ai_build = None
        drafts: list = []
        # Collected evidence strings from successful create/edit_instruction
        # tool calls — concatenated into the build's description (commit
        # message style) at the end of the harness run.
        harness_evidence: list = []
        prior_mode = self.mode

        try:
            seq_si = await self.project_manager.next_seq(self.db, self.current_execution)
            await self._emit_sse_event(SSEEvent(
                event="instructions.suggest.started",
                completion_id=str(self.system_completion_id),
                agent_execution_id=str(self.current_execution.id),
                seq=seq_si,
                data={}
            ))
        except Exception as e:
            logger.debug(f"Failed to emit harness started event: {e}")

        try:
            # === Lazy draft creation ===
            # Don't pre-seed an AI build here. If the harness actually runs
            # create_instruction / edit_instruction, those tools will lazily
            # create the draft on the first add_to_build call and write the
            # id back into runtime_ctx['training_build_id'], which we capture
            # below. This avoids accumulating empty drafts when the harness
            # runs but doesn't make any actual edits.
            self.training_build_id = None

            # === Build a knowledge-mode tool catalog ===
            knowledge_catalog_dicts = self.registry.get_catalog_for_plan_type(
                "action", self.organization, mode="knowledge", platform=self.platform
            )
            knowledge_catalog_dicts.extend(
                self.registry.get_catalog_for_plan_type(
                    "research", self.organization, mode="knowledge", platform=self.platform
                )
            )
            seen = set()
            unique = []
            for t in knowledge_catalog_dicts:
                if t['name'] not in seen:
                    unique.append(t)
                    seen.add(t['name'])
            # Notes gating (the harness reads notes as evidence; write tools are
            # hidden when the org setting is off, same as the main loop).
            _notes_cfg = self.organization_settings.get_config("enable_agent_notes") if self.organization_settings else None
            harness_notes_enabled = bool(getattr(_notes_cfg, "value", False)) if _notes_cfg is not None else False
            if not harness_notes_enabled:
                unique = [t for t in unique if t['name'] not in ('create_note', 'edit_note')]
            # report.tools covers every phase of the turn, harness included.
            unique = [t for t in unique if t['name'] not in self._disabled_tools]
            knowledge_tool_catalog = [ToolDescriptor(**t) for t in unique]

            if not knowledge_tool_catalog:
                logger.warning("Knowledge harness has no tools available; aborting")
                return

            # === Spin up a planner instance with the knowledge catalog ===
            # Native tool_use path (PlannerV3): no JSON envelope to parse, so
            # thinking-first models (e.g. Sonnet 5) work, and independent
            # calls (search + verify) batch in one decision.
            knowledge_planner = PlannerV3(
                model=self.small_model or self.model,
                tool_catalog=knowledge_tool_catalog,
                usage_session_maker=async_session_maker,
                usage_context=self.usage_limit_context,
            )

            # Format trigger reasons for prompt injection
            trigger_block = TriggerCondition.format_for_prompt(conditions)
            trigger_reason = "; ".join(c.get("name", "") for c in conditions) if conditions else ""

            # Use existing context view (already includes full session history)
            view = self.context_hub.get_view()
            instructions_text = view.static.instructions.render() if view.static.instructions else ""
            schemas_text = view.static.schemas.render() if getattr(view.static, "schemas", None) else ""
            try:
                messages_section = await self.context_hub.message_builder.build(max_messages=20)
                messages_context = messages_section.render() if messages_section else ""
            except Exception:
                messages_context = ""

            # Switch into knowledge mode for tool runner / mode checks
            self.mode = "knowledge"

            observation = None
            step_count = 0
            empty_decision_retries = 0

            for step in range(MAX_KNOWLEDGE_HARNESS_STEPS):
                if self.sigkill_event.is_set():
                    break
                step_count += 1

                user_name, user_note, user_memory, user_profile_attributes = await self._resolve_user_profile()
                planner_input = PlannerInput(
                    organization_name=self.organization.name,
                    artifact_brand=self._planner_brand_note(),
                    organization_ai_analyst_name=self.ai_analyst_name,
                    timezone=self.org_timezone,
                    locale=self.org_locale,
                    week_start=self.org_week_start,
                    instructions=instructions_text,
                    user_message=self.head_completion.prompt.get("content", "") if self.head_completion and self.head_completion.prompt else "",
                    schemas_combined=schemas_text,
                    messages_context=messages_context,
                    last_observation=observation,
                    past_observations=self.context_hub.observation_builder.tool_observations,
                    tool_catalog=knowledge_tool_catalog,
                    disabled_tools=sorted(self._disabled_tools),
                    mode="knowledge",
                    # Let the model batch independent calls (search + verify) in
                    # one decision; execution below still runs them serially.
                    parallel_tools_enabled=True,
                    current_model=getattr(self.small_model or self.model, "name", None),
                    trigger_conditions=trigger_block,
                    session_maturity=session_maturity,
                    external_platform=self.platform,
                    user_name=user_name,
                    user_note=user_note,
                    user_memory=None,  # personal memory never feeds the org-instruction harness
                    user_profile_attributes=user_profile_attributes,
                    notes_enabled=harness_notes_enabled,
                    notes_context=(await build_notes_context(self.db, str(self.report_id)) if harness_notes_enabled and self.report else None),
                    project_context=(await self._build_project_context()),
                )

                # Run the planner and capture the final decision
                final_decision = None
                async for evt in knowledge_planner.execute(
                    planner_input, self.sigkill_event, thinking=self._thinking_config
                ):
                    if evt.type == "planner.decision.final":
                        final_decision = evt.data
                        break

                # A decision object that exists but carries no content (no
                # action, no text, no reasoning) — or carries a planner error —
                # is treated exactly like no decision at all. It used to pass
                # the truthiness check below and get persisted, leaving a blank
                # "Planning (unknown)" block on otherwise-finished turns.
                _h_actions = list(getattr(final_decision, "actions", None) or []) if final_decision else []
                if final_decision is not None and not _h_actions and getattr(final_decision, "action", None):
                    _h_actions = [final_decision.action]
                _h_usable = bool(
                    final_decision is not None
                    and getattr(final_decision, "error", None) is None
                    and (
                        _h_actions
                        or (getattr(final_decision, "assistant_message", None) or "").strip()
                        or (getattr(final_decision, "final_answer", None) or "").strip()
                        or (getattr(final_decision, "reasoning_message", None) or "").strip()
                    )
                )
                if not _h_usable:
                    # One retry: a single malformed/empty reply must not end
                    # the phase empty-handed (the v2 envelope failure mode).
                    empty_decision_retries += 1
                    if empty_decision_retries > 1:
                        logger.warning("Knowledge harness: no usable decision twice in a row; stopping")
                        break
                    observation = {"summary": "The planner returned no decision; retrying."}
                    continue
                empty_decision_retries = 0

                # === Persist the harness plan_decision + decision block ===
                # Use a distinct loop_index namespace so the harness blocks don't
                # collide with main-loop blocks in upsert_block_for_decision's lookup.
                harness_loop_index = 1000 + step
                harness_plan_decision = None
                try:
                    decision_seq_h = await self.project_manager.next_seq(self.db, self.current_execution)
                    harness_plan_decision = await self.project_manager.save_plan_decision_from_model(
                        self.db,
                        agent_execution=self.current_execution,
                        seq=decision_seq_h,
                        loop_index=harness_loop_index,
                        planner_decision_model=final_decision,
                        phase="knowledge_harness",
                        persist_tool_intents=True,
                        max_tool_intents=4,
                    )
                except Exception as _pd_exc:
                    logger.warning(f"Knowledge harness: save_plan_decision_from_model failed: {_pd_exc!r}")

                harness_decision_block = None
                if harness_plan_decision is not None:
                    try:
                        harness_decision_block = await self.project_manager.upsert_block_for_decision(
                            self.db,
                            completion=self.system_completion,
                            agent_execution=self.current_execution,
                            plan_decision=harness_plan_decision,
                        )
                        if harness_decision_block is not None:
                            try:
                                block_schema = await serialize_block_v2(self.db, harness_decision_block)
                                seq_blk = await self.project_manager.next_seq(self.db, self.current_execution)
                                await self._emit_sse_event(SSEEvent(
                                    event="block.upsert",
                                    completion_id=str(self.system_completion_id),
                                    agent_execution_id=str(self.current_execution.id),
                                    seq=seq_blk,
                                    data={"block": block_schema.model_dump()},
                                ))
                            except Exception:
                                pass
                    except Exception as _blk_exc:
                        logger.warning(f"Knowledge harness: upsert_block_for_decision failed: {_blk_exc!r}")

                # Multi-action dispatch: v3 collects every tool_use block
                # emitted in one assistant message into decision.actions
                # (parallel batch: e.g. search_instructions + describe_tables).
                # Execution stays serial below; the win is fewer LLM steps.
                actions_list: list = list(getattr(final_decision, "actions", None) or [])
                if not actions_list and getattr(final_decision, "action", None):
                    actions_list = [final_decision.action]
                if not actions_list:
                    # Done (with or without analysis_complete): nothing to run.
                    break
                # Bound a single decision batch.
                actions_list = actions_list[:4]
                _harness_intents = {
                    int(te.action_index): te
                    for te in (
                        getattr(harness_plan_decision, "durable_tool_executions", [])
                        if harness_plan_decision is not None else []
                    )
                    if getattr(te, "action_index", None) is not None
                }

                step_observations: list = []

                def _record_harness_observation(_tn, _ti, _obs, _li=harness_loop_index):
                    """Append a harness tool result to the shared observation
                    history (mirrors the main loop). Without this the harness
                    only ever sees ``last_observation`` — one step deep — so it
                    cannot tell that an earlier step already captured a
                    learning, and re-captures it."""
                    try:
                        meta = self.registry.get_metadata(_tn)
                        if not meta or getattr(meta, "observation_policy", "on_trigger") != "never":
                            self.context_hub.observation_builder.add_tool_observation(
                                _tn, _ti, _obs or {}, loop_index=_li
                            )
                    except Exception:
                        pass

                for _h_action_index, action in enumerate(actions_list):
                    tool_name = self._repair_tool_name(action.name, [t.name for t in knowledge_tool_catalog])
                    action.name = tool_name
                    tool_input = action.arguments or {}
                    observation = None  # per-action; aggregated after the batch
                    tool_execution = _harness_intents.get(_h_action_index)

                    tool = self.registry.get(tool_name)
                    disabled = tool_name in self._disabled_tools or (
                        tool_name == "execute_mcp" and not self._mcp_offered)
                    if not tool or disabled:
                        logger.warning(f"Knowledge harness: {'disabled' if disabled else 'unknown'} tool '{tool_name}'")
                        observation = {
                            "summary": (f"Tool '{tool_name}' is switched off for this conversation; continue without it."
                                        if disabled else f"Unknown tool '{tool_name}'"),
                            "error": {"code": "disabled_by_request" if disabled else "unknown_tool", "message": tool_name},
                        }
                        if tool_execution is not None:
                            await self.project_manager.finish_tool_execution(
                                self.db,
                                tool_execution=tool_execution,
                                status="error",
                                success=False,
                                result_summary=observation["summary"],
                                result_json=observation,
                                error_message=observation["error"]["message"],
                                observation=observation,
                            )
                        step_observations.append({"tool": tool_name, **observation})
                        continue

                    # === Start tool execution tracking (persisted row + tool.started SSE) ===
                    if tool_execution is None:
                        tool_execution = await self.project_manager.start_tool_execution_from_models(
                            self.db,
                            agent_execution=self.current_execution,
                            plan_decision_id=(str(harness_plan_decision.id) if harness_plan_decision else None),
                            tool_name=tool_name,
                            tool_action=getattr(action, "type", None),
                            tool_input_model=tool_input,
                            provider_call_id=getattr(action, "id", None),
                            provider_name=getattr(action, "provider", None),
                            provider_signature=getattr(action, "signature", None),
                            action_index=_h_action_index,
                        )

                    runtime_ctx = {
                        "db": self.db,
                        "session_maker": self._session_maker,
                        "organization": self.organization,
                        "user": getattr(self.head_completion, 'user', None) if self.head_completion else None,
                        "settings": self.organization_settings,
                        "report": self.report,
                        "run_agent_ids": self._run_agent_ids(),
                        # Same gate as the submit_<list> tools (conversation switch,
                        # sub-agent profile): create_data offers `lists` to code only then.
                        "list_writes_allowed": bool(getattr(self, "_list_tool_routing", None)),
                        "run_agents": list(self.data_sources or []),
                        "deferred_mcp_tools": getattr(self, "_deferred_mcp_tools", None) or [],
                        "deferred_builtin_tools": self._deferred_builtin_entries(),
                        "response_locale": getattr(self, "response_locale", None),
                        "head_completion": self.head_completion,
                        "system_completion": self.system_completion,
                        "memory_injected_ids": getattr(self, "_memory_injected_ids", []),
                        "memory_trace": getattr(self, "_memory_trace", {}),
                        "project_files": await self._get_project_files(),
                        "agent_files": getattr(self, "agent_files", None) or [],
                        "project_manager": self.project_manager,
                        "model": self.model,
                        "reasoning_effort": tool_effort(getattr(self, "_reasoning_effort", None)),
                        "small_model": self.small_model,
                        "routing_controller": self._routing_controller,
                        "sigkill_event": self.sigkill_event,
                        "observation_context": self.context_hub.observation_builder.to_dict(),
                        "context_view": view,
                        "context_hub": self.context_hub,
                        "ds_clients": self.codegen_clients,
                        # Serializes tool-side reads of the shared long-lived DB
                        # session (schema resolution in create_data/inspect_data/
                        # write_csv) so parallel tool batches don't use the
                        # non-concurrency-safe AsyncSession at the same time.
                        "tool_db_lock": self._tool_db_lock,
                        # Short-lived sessions for tool-side READS that must not
                        # touch the shared session (see _tool_db_lock).
                        "read_session_maker": self._session_maker,
                        "usage_limit_context": self.usage_limit_context,
                        "training_build_id": self.training_build_id,
                        "agent_execution_id": str(self.current_execution.id) if self.current_execution else None,
                        "small_model": self.small_model,
                        "mode": "knowledge",
                        "is_eval_run": self.is_eval_run,
                        "platform": self.platform,
                        "platform_context": self.platform_context,
                        "tool_call_id": str(tool_execution.id) if tool_execution else None,
                        "pending_officejs_registry": pending_officejs_registry,
                        "secrets": await self._get_run_secrets(),
                    }
                    try:
                        seq_ts = await self.project_manager.next_seq(self.db, self.current_execution)
                        await self._emit_sse_event(SSEEvent(
                            event="tool.started",
                            completion_id=str(self.system_completion_id),
                            agent_execution_id=str(self.current_execution.id),
                            seq=seq_ts,
                            data={
                                "tool_name": tool_name,
                                "arguments": tool_input,
                                "tool_execution_id": str(tool_execution.id) if tool_execution is not None else None,
                            },
                        ))
                    except Exception:
                        pass

                    # Forward tool streaming events (tool.progress / stdout / partial / error)
                    # to the UI, same as the main loop. Keyed by tool_execution_id so the
                    # frontend routes them to this tool, not whatever block is last (the
                    # harness block only links its tool_execution once the tool finishes,
                    # so there is no block_id to send yet).
                    _harness_te_id = str(tool_execution.id) if tool_execution is not None else None

                    async def _harness_emit(ev: dict, _tn=tool_name, _ti=tool_input, _te_id=_harness_te_id):
                        try:
                            await self._handle_streaming_event(_tn, ev, _ti)
                        except Exception:
                            pass
                        if ev.get("type") in ("tool.progress", "tool.error", "tool.partial", "tool.stdout", "tool.confirmation"):
                            try:
                                seq_ev = await self.project_manager.next_seq(self.db, self.current_execution)
                                await self._emit_sse_event(SSEEvent(
                                    event=ev.get("type", "tool.progress"),
                                    completion_id=str(self.system_completion_id),
                                    agent_execution_id=str(self.current_execution.id),
                                    seq=seq_ev,
                                    data={"tool_name": _tn, "payload": ev.get("payload", {}), "tool_execution_id": _te_id},
                                ))
                            except Exception:
                                pass

                    tool_output = None
                    runtime_ctx["reasoning_callback"] = self._coder_reasoning_callback(
                        str(harness_decision_block.id) if harness_decision_block else None
                    )
                    try:
                        tool_result = await self.tool_runner.run(tool, tool_input, runtime_ctx, _harness_emit)
                    except Exception as run_err:
                        logger.warning(f"Knowledge harness tool '{tool_name}' raised: {run_err}")
                        observation = {
                            "summary": f"{tool_name} raised an error",
                            "error": {"code": "tool_error", "message": str(run_err)},
                        }
                        tool_result = None

                    # Capture lazily-created training_build_id back from the tool
                    # so subsequent harness tool calls share the same draft and the
                    # final submit step can act on it.
                    if runtime_ctx.get("training_build_id") and not self.training_build_id:
                        self.training_build_id = runtime_ctx["training_build_id"]

                    if tool_result is not None:
                        if isinstance(tool_result, dict) and "observation" in tool_result:
                            observation = tool_result.get("observation")
                            tool_output = tool_result.get("output")
                        else:
                            observation = tool_result
                            tool_output = None

                    # === Finish tool execution tracking + upsert block + emit tool.finished ===
                    try:
                        _is_stopped = bool(observation and observation.get("stopped"))
                        await self.project_manager.finish_tool_execution_from_models(
                            self.db,
                            tool_execution=tool_execution,
                            result_model=tool_output,
                            summary=observation.get("summary", "") if observation else "",
                            error_message=_observation_error_message(observation),
                            success=bool(observation and not _observation_failed(observation) and not _is_stopped),
                            observation=observation,
                        )
                    except Exception as _fin_err:
                        logger.warning(f"Knowledge harness: finish_tool_execution failed: {_fin_err!r}")

                    # Update the existing harness decision block with tool info (same
                    # helper used by the main loop — merges tool_execution into the
                    # decision block rather than creating a second block).
                    try:
                        updated_block = await self.project_manager.upsert_block_for_tool(
                            self.db,
                            completion=self.system_completion,
                            agent_execution=self.current_execution,
                            tool_execution=tool_execution,
                        )
                        if updated_block is not None:
                            try:
                                block_schema = await serialize_block_v2(self.db, updated_block)
                                seq_blk = await self.project_manager.next_seq(self.db, self.current_execution)
                                await self._emit_sse_event(SSEEvent(
                                    event="block.upsert",
                                    completion_id=str(self.system_completion_id),
                                    agent_execution_id=str(self.current_execution.id),
                                    seq=seq_blk,
                                    data={"block": block_schema.model_dump()},
                                ))
                            except Exception:
                                pass
                    except Exception as _btu_exc:
                        logger.warning(f"Knowledge harness: upsert_block_for_tool failed: {_btu_exc!r}")

                    try:
                        _is_stopped = bool(observation and observation.get("stopped"))
                        _tool_status = "stopped" if _is_stopped else ("error" if _observation_failed(observation) else "success")
                        seq_fin = await self.project_manager.next_seq(self.db, self.current_execution)
                        safe_result_json = None
                        if tool_output is not None:
                            try:
                                safe_result_json = json.loads(json.dumps(tool_output, default=str))
                            except Exception:
                                safe_result_json = {"summary": observation.get("summary", "") if observation else ""}
                        await self._emit_sse_event(SSEEvent(
                            event="tool.finished",
                            completion_id=str(self.system_completion_id),
                            agent_execution_id=str(self.current_execution.id),
                            seq=seq_fin,
                            data={
                                "tool_name": tool_name,
                                "tool_execution_id": str(tool_execution.id) if tool_execution is not None else None,
                                "status": _tool_status,
                                "result_summary": observation.get("summary", "") if observation else "",
                                "result_json": safe_result_json,
                                "duration_ms": getattr(tool_execution, "duration_ms", None),
                                "sub_timings_json": _timing_split(tool_execution),
                            },
                        ))
                    except Exception:
                        pass

                    if tool_result is None:
                        # tool raised — record and move to the next action
                        _record_harness_observation(tool_name, tool_input, observation)
                        step_observations.append({"tool": tool_name, **(observation or {"summary": f"{tool_name} produced no result"})})
                        continue

                    # Capture training_build_id if the tool created one
                    if runtime_ctx.get("training_build_id") and not self.training_build_id:
                        self.training_build_id = runtime_ctx["training_build_id"]

                    # Collect evidence from successful create/edit calls so we can
                    # stitch a build description ("commit message") at the end.
                    if tool_name in ("create_instruction", "edit_instruction"):
                        if isinstance(tool_output, dict) and tool_output.get("success") and isinstance(tool_input, dict):
                            ev_text = tool_input.get("evidence")
                            if ev_text:
                                verb = "Added" if tool_name == "create_instruction" else "Edited"
                                title = tool_output.get("title") or tool_input.get("title") or "instruction"
                                harness_evidence.append(f"- **{verb} {title}**: {ev_text}")

                    # Stream a partial event for create/edit instruction successes
                    if tool_name in ("create_instruction", "edit_instruction"):
                        inst_id = None
                        if isinstance(tool_output, dict):
                            inst_id = tool_output.get("instruction_id")
                        if inst_id:
                            try:
                                from app.models.instruction import Instruction
                                from sqlalchemy import select as _select
                                from sqlalchemy.orm import lazyload as _lazyload
                                # Only column reads (trigger_reason, ai_source) — suppress cascade
                                res = await self.db.execute(
                                    _select(Instruction).where(Instruction.id == inst_id).options(_lazyload("*"))
                                )
                                inst = res.scalar_one_or_none()
                            except Exception:
                                inst = None
                            if inst is not None:
                                # Tag the instruction with trigger metadata if not already set
                                try:
                                    if trigger_reason and not getattr(inst, 'trigger_reason', None):
                                        inst.trigger_reason = trigger_reason
                                    if not getattr(inst, 'ai_source', None):
                                        inst.ai_source = "completion"
                                    await self.db.commit()
                                except Exception:
                                    logger.warning("[agent] tagging an instruction failed; rolling back", exc_info=True)
                                    await self.db.rollback()

                                draft_payload = {
                                    "id": str(inst.id),
                                    "title": inst.title,
                                    "text": inst.text,
                                    "category": inst.category,
                                    "status": inst.status,
                                    "private_status": getattr(inst, 'private_status', None),
                                    "global_status": getattr(inst, 'global_status', None),
                                    "is_seen": getattr(inst, 'is_seen', None),
                                    "can_user_toggle": getattr(inst, 'can_user_toggle', None),
                                    "user_id": getattr(inst, 'user_id', None),
                                    "organization_id": str(inst.organization_id),
                                    "agent_execution_id": str(inst.agent_execution_id) if getattr(inst, 'agent_execution_id', None) else None,
                                    "trigger_reason": getattr(inst, 'trigger_reason', None),
                                    "created_at": inst.created_at.isoformat() if getattr(inst, 'created_at', None) else None,
                                    "updated_at": inst.updated_at.isoformat() if getattr(inst, 'updated_at', None) else None,
                                    "ai_source": getattr(inst, 'ai_source', None),
                                    "build_id": str(ai_build.id) if ai_build else None,
                                }
                                drafts.append(draft_payload)
                                try:
                                    seq_p = await self.project_manager.next_seq(self.db, self.current_execution)
                                    await self._emit_sse_event(SSEEvent(
                                        event="instructions.suggest.partial",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=seq_p,
                                        data={"instruction": draft_payload}
                                    ))
                                except Exception as e:
                                    logger.debug(f"Failed to emit harness partial event: {e}")

                    # Record this action's observation for the next planner step.
                    _record_harness_observation(tool_name, tool_input, observation)
                    step_observations.append({"tool": tool_name, **(observation or {"summary": f"{tool_name} finished"})})

                # Aggregate the batch into the next step's last_observation.
                if len(step_observations) == 1:
                    only = dict(step_observations[0])
                    only.pop("tool", None)
                    observation = only
                elif step_observations:
                    observation = {
                        "summary": f"{len(step_observations)} tool results this step",
                        "results": step_observations,
                    }

                # If the planner also flagged completion alongside the batch, exit.
                if getattr(final_decision, "analysis_complete", False):
                    break

            # === Submit AI build for review (don't auto-publish) ===
            # Only fires if a tool actually lazy-created a draft this harness run.
            if self.training_build_id and len(drafts) > 0:
                try:
                    from app.services.build_service import BuildService
                    build_service = BuildService()
                    # Attach a description built from tool-call evidence
                    # strings, if any. Kept simple — no second LLM call.
                    if harness_evidence:
                        try:
                            description = "\n".join(harness_evidence)
                            await build_service.update_build_description(
                                self.db, self.training_build_id, description
                            )
                        except Exception as desc_err:
                            logger.warning(f"Failed to set build description: {desc_err}")
                    await build_service.submit_build(self.db, self.training_build_id)
                    logger.info(
                        f"Knowledge harness submitted AI build {self.training_build_id} for approval "
                        f"with {len(drafts)} instructions ({step_count} steps)"
                    )
                    # Self Learning: react to this brand-new suggestion build per
                    # each affected agent's policy (auto-approve / auto-eval).
                    # Fire-and-forget; never blocks the harness. This is the
                    # knowledge-harness creation site — distinct from report
                    # training-mode finalize, which is intentionally NOT hooked.
                    try:
                        from app.services.agent_reliability_service import AgentReliabilityService
                        _sl_user_id = getattr(self.head_completion, "user_id", None) if self.head_completion else None
                        AgentReliabilityService().schedule_for_suggestion(
                            organization_id=str(self.organization.id),
                            build_id=str(self.training_build_id),
                            user_id=str(_sl_user_id) if _sl_user_id else None,
                        )
                    except Exception as sl_err:
                        logger.warning(f"Self Learning schedule failed for build {self.training_build_id}: {sl_err}")
                except Exception as submit_err:
                    logger.warning(f"Failed to submit AI build for approval: {submit_err}")

            try:
                seq_f = await self.project_manager.next_seq(self.db, self.current_execution)
                await self._emit_sse_event(SSEEvent(
                    event="instructions.suggest.finished",
                    completion_id=str(self.system_completion_id),
                    agent_execution_id=str(self.current_execution.id),
                    seq=seq_f,
                    data={"instructions": drafts}
                ))
            except Exception as e:
                logger.debug(f"Failed to emit harness finished event: {e}")

        except Exception as e:
            logger.warning(f"Knowledge harness failed (non-critical): {e}", exc_info=True)
            try:
                seq_e = await self.project_manager.next_seq(self.db, self.current_execution)
                await self._emit_sse_event(SSEEvent(
                    event="instructions.suggest.finished",
                    completion_id=str(self.system_completion_id),
                    agent_execution_id=str(self.current_execution.id),
                    seq=seq_e,
                    data={"instructions": drafts, "error": str(e)}
                ))
            except Exception:
                pass
        finally:
            # Restore the original mode
            self.mode = prior_mode

    def _bind_usage_context_loop(self) -> None:
        """Tell the usage context which loop the run belongs to.

        `LLM.inference` is sync, so its quota pre-check is dispatched through
        `UsageLimitContext.run_blocking`. With no loop wired, run_blocking
        falls back to `asyncio.run()` and the check executes on a loop of its
        own. That survives only while the quota cache is warm: on the run's
        FIRST call the check reads the DB, and a connection created on this
        loop cannot be used from that one — asyncpg raises "got Future
        attached to a different loop" (aiosqlite happens to tolerate it,
        which is why this only ever showed up on Postgres).

        Title generation made that first call move to the start of the run, so
        it hit exactly this and every report stayed "untitled report" on
        Postgres deployments. Binding the loop makes run_blocking marshal the
        check back here instead — the same wiring
        `code_execution.execute_code_async` does before its own thread hop.
        """
        if self.usage_limit_context is None:
            return
        try:
            self.usage_limit_context.loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop (sync caller): nothing to bind.
            pass

    def _start_title_generation(self, prompt_text: str) -> None:
        """Kick off report-title generation the instant the prompt is read.

        The title used to be generated after the planner loop finished, so a
        report sat on "untitled report" in the sidebar for the whole run (often
        minutes). The prompt alone is what the title is really derived from, so
        it runs here instead, concurrently with context priming and planning,
        and lands in the UI seconds after send (see `report.title.updated`).

        The task reference is kept on `self` and awaited in main_execution's
        finally: a discarded `asyncio.create_task` is only weakly referenced by
        the loop and was routinely garbage-collected mid-LLM-call on Postgres,
        which is what silently skipped the title before.

        Gated on the title VALUE, not on "is this the first completion", so a
        transient failure retries on the next turn instead of leaving the report
        untitled forever.
        """
        if getattr(self, "_is_sub_agent", False):
            return
        if self._title_task is not None:
            return
        if not self.report or not self.head_completion:
            return
        current_title = (getattr(self.report, "title", "") or "").strip().lower()
        if current_title not in PLACEHOLDER_REPORT_TITLES:
            return
        if not (prompt_text or "").strip():
            return
        # Capture the id as a plain string now, while self.db is open: the task
        # re-fetches in its own session, so reading self.report_id later (after
        # the request session closes) can't raise "Instance is not bound to a
        # Session" — the bug that used to skip title generation on Postgres.
        report_id = str(self.report_id)
        # The title call is the run's first LLM call and runs in a worker
        # thread, so the quota pre-check must be able to come back to this
        # loop — see _bind_usage_context_loop.
        self._bind_usage_context_loop()
        self._title_task = asyncio.create_task(
            self._generate_title_background(prompt_text, report_id),
            name="agent.report_title",
        )

    async def _await_title_generation(self) -> None:
        """Let the title task land before the turn closes.

        It is kicked off at prompt time and normally finished long before the
        planner is, so this is usually a no-op — but awaiting keeps the task
        strongly referenced to the end, and guarantees the SSE event is enqueued
        before [DONE] in the rare case the run is faster than the small model.
        Shielded + bounded so a stuck title call can never pin the turn open.
        """
        task = self._title_task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=30)
        except Exception as e:
            logger.warning(f"Report title still pending at turn end: {e}")

    async def _generate_title_background(self, prompt_text: str, report_id: str):
        """Generate, persist and stream the report title in its own DB session.

        Persisting is a single conditional UPDATE rather than read-check-write:
        this now runs while the user is looking at the report and may rename it
        by hand in the same second, and the WHERE clause makes that rename win
        without a TOCTOU window. `rowcount` also tells us whether we actually
        titled the report, which is what gates the SSE event — no event when
        another turn (or the user) got there first.
        """
        try:
            SessionLocal = self._session_maker
            async with SessionLocal() as session:
                try:
                    title = await self.reporter.generate_report_title(prompt_text)
                    if not title or not title.strip():
                        logger.warning("Title generation returned empty result")
                        return
                    title = title.strip()
                    result = await session.execute(
                        sa_update(Report)
                        .where(
                            Report.id == report_id,
                            func.lower(func.trim(func.coalesce(Report.title, ""))).in_(
                                PLACEHOLDER_REPORT_TITLES
                            ),
                        )
                        .values(title=title)
                    )
                    await session.commit()
                    if not result.rowcount:
                        logger.info(f"Report {report_id} already titled; skipping")
                        return
                    logger.info(f"Report title updated to: {title}")
                except Exception as e:
                    logger.error(f"Failed to generate/update report title: {e}")
                    return
        except Exception as e:
            logger.error(f"Failed to create session for title generation: {e}")
            return

        # Stream it: the report page swaps its header/tab title and hands the
        # sidebar (layouts/default.vue) the new value, both animated, without
        # waiting for the run to finish and refetch the report.
        try:
            await self._emit_sse_event(SSEEvent(
                event="report.title.updated",
                completion_id=str(self.system_completion_id) if self.system_completion_id else None,
                agent_execution_id=str(self.current_execution.id) if self.current_execution else None,
                data={"report_id": report_id, "title": title},
            ))
        except Exception as e:
            logger.warning(f"Failed to emit report.title.updated: {e}")

    async def _handle_context_overflow(self, provider_message: Optional[str]) -> None:
        """React to a context_length rejection before the retry runs.

        Two levers, both aimed at making the retry non-deterministic (the
        same trim with the same token estimate would just fail again):
        - shrink the effective window trim_context_to_budget uses for the
          rest of the run (exact when the provider message carries the
          actual/limit numbers, geometric otherwise);
        - force one synchronous compaction pass. The build-time trigger is
          threshold-based and advisory; an overflow is proof it fired too
          late, so the retried turn should plan against the compacted
          transcript, not race a background task.
        """
        _prev = getattr(self, "_context_budget_factor", 1.0)
        self._context_budget_factor = _shrunk_context_factor(_prev, provider_message)
        logger.info(
            "[agent] context overflow: trim budget factor %.2f -> %.2f",
            _prev, self._context_budget_factor,
        )
        # Decay the in-run transcript too. The compaction service folds
        # *completions* — cross-turn history — and does nothing about a
        # transcript that grew too large inside a single turn, which is the
        # more likely cause when a run does many tool calls. Applied on every
        # overflow (not once per run) because each rejection tightens the
        # factor, so a second overflow should decay harder than the first.
        try:
            from app.ai.agents.planner.transcript_bridge import transcript_budget_tokens
            budget = int(
                transcript_budget_tokens(
                    type("_S", (), {
                        "context_window_tokens": getattr(self.model, "context_window_tokens", None)
                    })()
                )
                * self._context_budget_factor
            )
            stats = self.transcript.fit_to_budget(max(budget, 1))
            if stats.get("digested") or stats.get("dropped") or stats.get("images_released"):
                logger.info(
                    "[agent] context overflow: transcript %d->%d tokens "
                    "(digested=%d dropped=%d images_released=%d)",
                    stats["before"], stats["after"], stats["digested"], stats["dropped"],
                    stats.get("images_released", 0),
                )
        except Exception:
            logger.warning("[agent] overflow transcript decay failed", exc_info=True)

        # Fold history synchronously too: the provider just proved the prompt
        # is too big, so the retry must plan against the compacted transcript
        # — not race a background task. Bounded per run; each attempt runs
        # against the tightened factor above.
        self._overflow_attempts = int(getattr(self, "_overflow_attempts", 0) or 0) + 1
        # A sub-agent has no report history in its prompt to fold.
        if self._overflow_attempts <= MAX_OVERFLOW_COMPACTIONS and not getattr(self, "_is_sub_agent", False):
            logger.info(
                "[agent] context overflow %d/%d: forcing synchronous compaction",
                self._overflow_attempts, MAX_OVERFLOW_COMPACTIONS,
            )
            try:
                await self._sync_fold(mode="overflow")
            except Exception:
                logger.warning("[agent] overflow compaction failed", exc_info=True)

    async def _run_auto_compaction(
        self, force: bool = False, mode: str = "auto_bg", max_tail_rows: Optional[int] = None,
    ) -> dict:
        """Fold turns older than the protected tail into the report's rolling
        summary (ContextCompactionService). Runs in its own DB session
        (report and organization re-fetched by id — self.report /
        self.organization may be detached, same pitfall as title generation),
        so it can overlap the agent loop; later context builds pick up the
        advanced watermark. The small model writes the summary; self.model —
        the model that receives the prompt — sizes it. Fail-open: any error
        logs and leaves rendering exactly as it was."""
        import logging
        logger = logging.getLogger(__name__)
        result: dict = {"status": "skipped"}
        try:
            if not self.report:
                return result
            model = self.small_model or self.model
            if model is None:
                return result
            from app.services.context_compaction_service import context_compaction_service
            from app.models.organization import Organization
            report_id = str(self.report_id)
            organization_id = str(self.organization.id) if self.organization else None
            SessionLocal = self._session_maker
            async with SessionLocal() as session:
                from sqlalchemy.orm import lazyload as _lazyload
                report = (await session.execute(
                    select(Report).where(Report.id == report_id).options(_lazyload("*"))
                )).scalar_one_or_none()
                organization = None
                if organization_id:
                    # Organization.settings is lazy='joined', so this re-fetch
                    # carries the settings the digest path needs.
                    organization = (await session.execute(
                        select(Organization).where(Organization.id == organization_id)
                    )).scalar_one_or_none()
                if report is None or organization is None:
                    return result
                result = await context_compaction_service.compact(
                    session, report, organization, model,
                    force=force, mode=mode, budget_model=self.model or model,
                    max_tail_rows=max_tail_rows,
                    budget_factor=float(getattr(self, "_context_budget_factor", 1.0) or 1.0),
                )
                if result.get("status") == "compacted":
                    logger.info(
                        f"Auto-compacted report {report_id} ({mode}): "
                        f"{result.get('compacted_turns')} turns, ~{result.get('tokens_compacted')} tokens"
                    )
                    if mode == "auto_bg":
                        # The in-run transcript still carries the folded turns
                        # in detail; the governor swaps them out when it needs
                        # the room.
                        self._history_reload_pending = True
                    # Live visibility: the kickoff SSE stream is still open here
                    # (event_queue.finish() runs after main_execution returns),
                    # so the page can move the watermark-anchored divider and
                    # refresh the usage popover without a reload.
                    await self._emit_compaction_event("context.compacted", {
                        "status": "compacted",
                        "trigger": mode,
                        "covers_until_completion_id": result.get("covers_until_completion_id"),
                        "compacted_turns": result.get("compacted_turns"),
                        "covered_turns": result.get("covered_turns"),
                        "tokens_compacted": result.get("tokens_compacted"),
                        "tokens_compacted_total": result.get("tokens_compacted_total"),
                        "history_tokens_before": result.get("history_tokens_before"),
                        "history_tokens_after": result.get("history_tokens_after"),
                        "method": result.get("method"),
                        "degraded": result.get("degraded"),
                    })
        except Exception as e:
            logger.warning(f"Auto compaction skipped: {e}")
        return result

    async def _emit_compaction_event(self, event: str, data: dict) -> None:
        if not self.event_queue:
            return
        try:
            await self.event_queue.put(SSEEvent(
                event=event,
                completion_id=str(self.system_completion_id) if self.system_completion else None,
                data=data,
            ))
        except Exception as e:
            logger.warning(f"Failed to emit {event} event: {e}")

    async def _reload_history_after_fold(self):
        """After the watermark moved, rebuild the history the planner sees:
        the messages section (summary + post-watermark window) and the
        rehydrated history prefix of the in-run transcript, which was loaded
        before the fold and still holds the folded turns in detail."""
        # This run's own completion is already represented, live, in the
        # transcript suffix (with its images and provider state); rebuilding
        # it from the DB too would replay every call of this run twice.
        try:
            if self.system_completion_id:
                self.context_hub.message_builder.durable_exclude_completion_ids = {
                    str(self.system_completion_id)
                }
        except Exception:
            pass
        await self.context_hub.refresh_warm()
        view = self.context_hub.get_view()
        self._history_reload_pending = False
        if getattr(self, "_is_sub_agent", False):
            return view
        try:
            durable = self.context_hub.message_builder.get_durable_transcript()
            k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
            new_turns = list(durable.turns) if durable is not None else []
            self.transcript.turns = new_turns + self.transcript.turns[k:]
            self.transcript.history_turn_count = len(new_turns)
        except Exception:
            logger.warning("[context] transcript history reload failed", exc_info=True)
        return view

    async def _sync_fold(self, mode: str = "auto_sync", max_tail_rows: Optional[int] = None) -> dict:
        """Fold history now, before the next request, and reload it.

        A background fold already in flight is awaited instead of racing it
        (the service would coalesce to already_running anyway)."""
        bg = getattr(self, "_compaction_task", None)
        if bg is not None and not bg.done():
            try:
                await asyncio.wait_for(asyncio.shield(bg), timeout=60)
            except Exception as e:
                logger.warning(f"[context] background fold did not finish in time: {e}")
        await self._emit_compaction_event("context.compacting", {"trigger": mode})
        result = await self._run_auto_compaction(force=True, mode=mode, max_tail_rows=max_tail_rows)
        status = result.get("status")
        if status != "compacted":
            # Clear the transient "Compacting…" row; nothing moved.
            await self._emit_compaction_event("context.compacted", {"status": status, "trigger": mode})
        if status == "compacted" or self._history_reload_pending:
            await self._reload_history_after_fold()
        return result

    async def _load_ctx_anchor(self) -> None:
        """Seed the token anchor from the last request of a previous run, so
        the first request of this run is measured from reality too."""
        if self._ctx_anchor_loaded or not self.report:
            return
        self._ctx_anchor_loaded = True
        if getattr(self, "_is_sub_agent", False):
            # The report's anchor measures the PARENT's prompt; a child
            # calibrates from its own first request instead.
            return
        try:
            from app.services.context_compaction_service import ContextCompactionService
            async with self._session_maker() as session:
                state = await ContextCompactionService.get_state(session, str(self.report_id))
                offset = ContextCompactionService.anchor_offset(state)
            if offset is not None and not self._ctx_anchor.known:
                self._ctx_anchor = TokenAnchor(offset=offset, known=True)
        except Exception:
            logger.debug("[context] anchor load skipped", exc_info=True)

    async def _persist_ctx_anchor(self) -> None:
        pair = getattr(self, "_ctx_anchor_pair", None)
        if not self.report or not pair:
            return
        if getattr(self, "_is_sub_agent", False):
            return
        try:
            from app.services.context_compaction_service import ContextCompactionService
            async with self._session_maker() as session:
                await ContextCompactionService.record_prompt_anchor(
                    session, str(self.report_id), pair[0], pair[1],
                )
        except Exception:
            logger.debug("[context] anchor persist skipped", exc_info=True)

    def _history_tokens(self, planner_input) -> int:
        """Estimated size of cross-turn history in this request: the rendered
        conversation section plus the transcript's rehydrated history turns."""
        from app.ai.context.context_budget import estimate_text_tokens
        total = estimate_text_tokens(getattr(planner_input, "messages_context", None) or "")
        try:
            k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
            total += sum(t.tokens() for t in self.transcript.turns[:k])
        except Exception:
            pass
        return total

    async def _govern_context(self, planner_input, messages_section=None) -> dict:
        """The context budget ladder, run before every planner request.

        One budget (budget_for(self.model)), one measurement (estimate of the
        planner input + the provider-calibrated anchor offset), rungs from
        cheapest information loss to most expensive, stopping as soon as the
        prompt fits:

          1. below cheap_at → send as is
          2. cheap, no LLM: decay old tool results in the transcript (history
             turns included) and render older history more compactly; also
             start a background fold so the summary is ready ahead of need
          3. still ≥ summarize_at and the history beyond the protected tail is
             worth folding → fold it into the rolling summary NOW and reload
             it (once per run; a finished background fold is swapped in
             without another LLM call; a provider overflow forces its own
             fold in _handle_context_overflow)
          4. the caller's trim_context_to_budget is the last resort; it pins
             the summary and the opening exchange.

        Fail-open: any error leaves the planner input as built."""
        stats = {"before": None, "after": None, "rungs": []}
        try:
            await self._load_ctx_anchor()
            budget = budget_for(self.model, factor=getattr(self, "_context_budget_factor", 1.0))
            n = self._ctx_anchor.measure(estimate_planner_input_tokens(planner_input))
            stats["before"] = n

            # Window exhaustion, independent of tokens: the live window has a
            # row cap, and rows past it are in neither the window nor the
            # summary. A long conversation of short turns never reaches the
            # token thresholds, so without this the oldest unsummarized turns
            # (the opening ask among them) would silently fall away. Fold them
            # now, keeping at most half a window verbatim so the fold makes room.
            dropped = int(getattr(messages_section, "dropped_count", 0) or 0) if messages_section is not None else 0
            if dropped > 0 and not getattr(self, "_is_sub_agent", False) and not self._sync_fold_done:
                self._sync_fold_done = True
                result = await self._sync_fold(
                    mode="auto_sync",
                    max_tail_rows=max(DEFAULT_CONTEXT_LIMITS["messages_max"] // 2, 2),
                )
                stats["rungs"].append(f"fold_window:{result.get('status')}")
                new_section = getattr(getattr(self.context_hub.get_view(), "warm", None), "messages", None)
                if new_section is not None:
                    messages_section = new_section
                    planner_input.messages_context = new_section.render()
                n = self._ctx_anchor.measure(estimate_planner_input_tokens(planner_input))
                logger.info(
                    "[context] governor window full: %d row(s) past the live window, fold=%s",
                    dropped, result.get("status"),
                )

            if n < budget.cheap_at:
                stats["after"] = n
                return stats

            # How much history is there to fold at all? The fixed prompt
            # (system prompt, tools, schemas) can sit above the thresholds on
            # its own — folding an empty history would only flash a
            # "Compacting…" row and spend nothing useful.
            # A sub-agent never sees the report's conversation
            # (_apply_sub_agent_planner_input clears it on purpose): it gets
            # transcript budgeting only — no history re-render, no report fold.
            is_child = bool(getattr(self, "_is_sub_agent", False))
            history_tokens = 0 if is_child else self._history_tokens(planner_input)
            # A fold keeps the protected tail and replaces the rest with a
            # summary of up to summary_max tokens — it only pays off when the
            # history beyond the tail is clearly bigger than that. Without
            # this, a prompt held high by its fixed part (system prompt, tool
            # catalog) folds two turns on every request for no gain and adds
            # an LLM round-trip before each reply.
            excess = history_tokens - budget.tail_tokens
            fold_min = max(budget.summary_max, int(budget.usable * 0.1))
            worth_sync = (not is_child) and (excess >= fold_min or (n >= budget.usable and excess > 0))
            worth_bg = (not is_child) and excess >= fold_min // 2

            # Rung 2a — prepare ahead (non-blocking).
            if worth_bg:
                self._schedule_background_fold()

            # Rung 2b — decay old tool results in the transcript. Aim to get
            # back under the cheap threshold, but never strip more than ~40%
            # per request unless the prompt would not fit at all: when the
            # fixed prompt alone is over the threshold, decaying this run's
            # own tool results to nothing would not fix it.
            transcript = getattr(planner_input, "transcript", None)
            if transcript is not None and getattr(transcript, "turns", None):
                t_tokens = transcript.tokens()
                rest = max(n - t_tokens, 0)
                if n >= budget.usable:
                    t_budget = max(budget.usable - rest, 1)
                else:
                    t_budget = max(budget.cheap_at - rest, int(t_tokens * 0.6), 1)
                if t_budget < t_tokens:
                    t_stats = transcript.fit_to_budget(t_budget)
                    if t_stats.get("digested") or t_stats.get("dropped") or t_stats.get("images_released"):
                        stats["rungs"].append("transcript_decay")
                    n = self._ctx_anchor.measure(estimate_planner_input_tokens(planner_input))

            # Rung 2c — render older history more compactly.
            if messages_section is not None and n >= budget.cheap_at and not is_child:
                for level in (1, 2):
                    planner_input.messages_context = messages_section.render(decay_level=level)
                    stats["rungs"].append(f"history_decay_{level}")
                    n = self._ctx_anchor.measure(estimate_planner_input_tokens(planner_input))
                    if n < budget.cheap_at:
                        break

            # Rung 3 — fold now.
            if n >= budget.summarize_at and not is_child and (
                self._history_reload_pending or (worth_sync and not self._sync_fold_done)
            ):
                if self._history_reload_pending:
                    # A background fold already moved the watermark: swap the
                    # folded turns out of this request — no LLM call needed.
                    view = await self._reload_history_after_fold()
                    result = {"status": "reloaded"}
                else:
                    self._sync_fold_done = True
                    result = await self._sync_fold(mode="auto_sync")
                    view = self.context_hub.get_view()
                stats["rungs"].append(f"fold:{result.get('status')}")
                new_section = getattr(getattr(view, "warm", None), "messages", None)
                if new_section is not None:
                    messages_section = new_section
                    planner_input.messages_context = new_section.render(
                        decay_level=2 if "history_decay_2" in stats["rungs"] else (1 if "history_decay_1" in stats["rungs"] else 0)
                    )
                n = self._ctx_anchor.measure(estimate_planner_input_tokens(planner_input))
            stats["after"] = n
            logger.info(
                "[context] governor window=%d usable=%d cheap_at=%d summarize_at=%d "
                "tokens %d -> %d history=%d rungs=%s anchor_offset=%s",
                budget.window, budget.usable, budget.cheap_at, budget.summarize_at,
                stats["before"], n, history_tokens, ",".join(stats["rungs"]) or "-",
                self._ctx_anchor.offset if self._ctx_anchor.known else "n/a",
            )
        except Exception:
            logger.warning("[context] governor failed; sending the prompt as built", exc_info=True)
        return stats

    def _checkins_enabled(self) -> bool:
        """Agent check-ins org setting (lab, off by default). Checked first so a
        disabled org never spawns the planning task or pays for an LLM call."""
        if self.mode == "training" or self.is_eval_run:
            return False
        # A check-in reaches the user only through notify; with notify off
        # for this conversation it could never deliver, so don't plan one.
        if "notify" in self._disabled_tools:
            return False
        try:
            from app.services.checkin_policy import feature_enabled
            return feature_enabled(self.organization_settings)
        except Exception:
            return False

    def _follow_ups_enabled(self) -> bool:
        """True only for web sessions (platform is None) when the org's
        enable_follow_ups setting is on. Slack/Teams/Email/Excel/scheduled runs
        all carry a non-null platform and are excluded. An API caller can also
        decline them for the conversation (report.follow_ups=false) or for one
        request (prompt.follow_ups=false)."""
        if self.platform is not None or getattr(self, "_is_sub_agent", False):
            return False
        if self._request_disables("follow_ups"):
            return False
        if not self.organization_settings:
            return False
        cfg = self.organization_settings.get_config("enable_follow_ups")
        if not cfg:
            return False
        if getattr(cfg, "state", None) and cfg.state != "enabled":
            return False
        return bool(getattr(cfg, "value", False))

    def _is_trivial_turn(self, used_tools: bool) -> bool:
        """A greeting / thanks / one-word turn that ran no tools has nothing to
        follow up on; asking the small model anyway makes it invent chips
        (echoing the assistant's own reply, or topics never discussed)."""
        if used_tools:
            return False
        return len(self._follow_ups_user_message().split()) <= 3

    def _request_disables(self, key: str) -> bool:
        """The conversation (report.<key>) or this request (prompt.<key>) set
        it to false. It can only switch a feature off; the org setting still
        decides whether it is on at all."""
        if self._report_opt_outs.get(key) is False:
            return True
        prompt = getattr(self.head_completion, "prompt", None)
        return isinstance(prompt, dict) and prompt.get(key) is False

    def _follow_ups_user_message(self) -> str:
        prompt = getattr(self.head_completion, "prompt", None)
        content = prompt.get("content") if isinstance(prompt, dict) else None
        return content if isinstance(content, str) else ""

    async def _resolve_response_language(self):
        from app.ai.response_language import resolve_response_locale
        from sqlalchemy import select
        # Persist in the existing encrypted prompt metadata: no global UI change
        # and no schema migration. Replays reuse the original response language.
        from app.ai.response_language import SUPPORTED_LOCALES
        saved = (self.system_completion.prompt or {}).get("response_locale")
        if saved in SUPPORTED_LOCALES:
            self.response_locale = saved
        else:
            head_prompt = self.head_completion.prompt or {}
            trigger = getattr(self.head_completion, "trigger_source", None)
            # Child work is not the visible conversation's language authority.
            prior = (await self.db.execute(
                select(Completion).where(
                    Completion.report_id == self.report_id,
                    Completion.role == "system",
                    Completion.turn_index < self.system_completion.turn_index,
                    (Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent"),
                ).order_by(Completion.turn_index.desc()).limit(1)
            )).scalars().first()
            previous = (prior.prompt or {}).get("response_locale") if prior else None
            inherited = head_prompt.get("response_locale") if trigger else None
            original = head_prompt.get("response_original_request") if trigger else None
            self.response_locale = await resolve_response_locale(
                self.reporter.infer_response_language,
                self._follow_ups_user_message(), previous, self.org_locale or "en",
                trigger_source=trigger, inherited=inherited, original_request=original,
            )
            self.system_completion.prompt = {
                **(self.system_completion.prompt or {}), "response_locale": self.response_locale,
            }
            await self.db.commit()
        # Replays and pre-seeded machine turns must also notify live clients.
        await self._emit_sse_event(SSEEvent(
            event="completion.language", completion_id=str(self.system_completion_id),
            data={"locale": self.response_locale},
        ))

    async def _emit_citations(self):
        """Emit ``completion.citations``: the sources the answer's markers
        name, numbered (app.services.completion_citations), so a streaming API
        caller gets what the JSON response lists in ``citations``. Sent before
        ``completion.finished``, once the answer is saved; skipped when the
        answer cites nothing or the request turned citations off. Best-effort:
        never raises."""
        if not self.event_queue or not self.system_completion or self._request_disables("citations"):
            return
        try:
            from app.services.completion_citations import completion_citations
            citations = await completion_citations(self.db, str(self.system_completion_id))
        except Exception as e:
            logger.warning(f"[agent] citations lookup failed: {e!r}")
            return
        if not citations:
            return
        try:
            await self.event_queue.put(SSEEvent(
                event="completion.citations",
                completion_id=str(self.system_completion_id),
                data={"citations": citations},
            ))
        except Exception as e:
            logger.warning(f"[agent] failed to emit citations event: {e!r}")

    async def _generate_and_emit_follow_ups(self):
        """Generate follow-up questions on the small model, persist them on the
        system completion, and emit a `completion.follow_ups` SSE event so the UI
        renders chips live (before [DONE]). Best-effort: never raises."""
        import logging
        logger = logging.getLogger(__name__)

        try:
            messages_section = await self.context_hub.message_builder.build(max_messages=8)
            messages_context = messages_section.render()
        except Exception:
            try:
                messages_context = await self.context_hub.get_messages_context(max_messages=8)
            except Exception:
                messages_context = ""

        if not messages_context:
            return

        # Gather grounding context for both modes. Chat/deep suggestions reference
        # real schema dimensions; training suggestions reason about what the
        # instruction set covers vs. the schema (gaps/conflicts/overlap), so both
        # need schema + instructions. The per-mode framing happens in the Reporter.
        mode = self.mode or "chat"
        schemas_context = ""
        instructions_context = ""
        try:
            schemas_ctx = await self.context_hub.schema_builder.build(with_stats=False)
            schemas_context = schemas_ctx.render_combined(
                top_k_per_ds=self.top_k_schema, index_limit=INDEX_LIMIT
            )
        except Exception:
            try:
                view = self.context_hub.get_view()
                schemas_context = view.static.schemas.render() if getattr(view.static, "schemas", None) else ""
            except Exception:
                schemas_context = ""
        try:
            instr_section = await self.context_hub.instruction_builder.build()
            instructions_context = instr_section.render()
        except Exception:
            instructions_context = ""
        # Keep the small-model call cheap — cap the grounding context. Training
        # mode is about curating instructions, so give it more instruction budget.
        schemas_context = (schemas_context or "")[:6000]
        instructions_context = (instructions_context or "")[: (6000 if mode == "training" else 3000)]

        questions = await self.reporter.generate_follow_ups(
            messages_context,
            mode=mode,
            schemas_context=schemas_context,
            instructions_context=instructions_context,
            user_message=self._follow_ups_user_message(),
        )
        if not questions:
            return

        # Persist on the system completion (reassign so SQLAlchemy detects the
        # JSON change — same pattern as judge_json).
        try:
            self.system_completion.follow_ups = list(questions)
            self.db.add(self.system_completion)
            await self.db.commit()
        except Exception as e:
            logger.warning(f"Failed to persist follow_ups: {e}")
            try:
                await self.db.rollback()
            except Exception:
                pass

        # Emit live so the chips appear without waiting for a reload.
        if self.event_queue:
            try:
                await self.event_queue.put(SSEEvent(
                    event="completion.follow_ups",
                    completion_id=str(self.system_completion_id),
                    data={"questions": list(questions)},
                ))
            except Exception as e:
                logger.warning(f"Failed to emit follow_ups event: {e}")

    def _build_slim_context_snapshot(self, view, top_k_schema: int = 10) -> dict:
        """
        Build a slim context snapshot that only includes usage tracking data.
        
        Excludes full schemas and instructions to avoid redundant storage.
        Only saves what was actually sent to the LLM.
        """
        # Usage summaries first; a section whose summary was built is then left
        # out of the dump entirely (it used to be dumped in full — schemas and
        # instructions are the largest parts of the view — and discarded).
        schemas_usage = None
        instructions_usage = None
        try:
            if view.static.schemas:
                schemas_usage = view.static.schemas.get_usage_snapshot(top_k_per_ds=top_k_schema).model_dump()
        except Exception:
            schemas_usage = None  # Usage tracking is optional, don't fail if it errors
        try:
            if view.static.instructions and view.static.instructions.items:
                instructions_usage = [item.model_dump() for item in view.static.instructions.items]
        except Exception:
            instructions_usage = None

        drop = set()
        if schemas_usage is not None:
            drop.add("schemas")
        if instructions_usage is not None:
            drop.add("instructions")
        data = view.model_dump(exclude={"static": drop} if drop else None)

        if schemas_usage is not None:
            data["schemas_usage"] = schemas_usage
            data.setdefault("static", {})["schemas"] = None
        if instructions_usage is not None:
            data["instructions_usage"] = instructions_usage
            data.setdefault("static", {})["instructions"] = None
        # Snapshots are readable in the trace by admins; user memory is private.
        from app.services.memory_privacy import scrub_context_snapshot
        return scrub_context_snapshot(data)

    async def _save_post_tool_snapshots(self, view, tool_execution_ids: list):
        """One post_tool context snapshot for a finished tool batch, back-filled
        onto each tool execution. Background off single-writer; inline (on the
        writer session) in single-writer mode."""
        exec_id = str(self.current_execution.id)
        snap_data = self._build_slim_context_snapshot(view, top_k_schema=self.top_k_schema)

        async def _save():
            try:
                from app.models.agent_execution import AgentExecution as _AE
                from app.models.tool_execution import ToolExecution as _TE
                async with self._writes_session() as bg_db:
                    bg_exec = (await bg_db.execute(
                        select(_AE).options(lazyload("*")).where(_AE.id == exec_id)
                    )).scalar_one_or_none()
                    if not bg_exec:
                        return
                    snap = await self.project_manager.save_context_snapshot(
                        bg_db, agent_execution=bg_exec,
                        kind="post_tool", context_view_json=snap_data,
                    )
                    if not snap:
                        return
                    await bg_db.execute(
                        sa_update(_TE).where(_TE.id.in_(tool_execution_ids)).values(context_snapshot_id=str(snap.id))
                    )
                    await bg_db.commit()
            except Exception as _e:
                logger.warning(f"[agent] post_snap failed: {_e!r}")

        if self._use_single_write_session():
            await _save()
        else:
            asyncio.create_task(_save())

    async def _save_context_snapshot_background(self, kind: str, context_view_json: dict, prompt_text: str = ""):
        """Save context snapshot. Routes through _writes_session so single-
        writer mode shares self._writes (no fresh session, no contention),
        while legacy mode opens a fresh short-lived session as before."""
        try:
            async with self._writes_session() as session:
                try:
                    # Re-fetch agent execution in this session (columns only)
                    _AE = type(self.current_execution)
                    agent_execution = (await session.execute(
                        select(_AE).options(lazyload("*")).where(_AE.id == str(self.current_execution.id))
                    )).scalar_one_or_none()
                    if agent_execution:
                        await self.project_manager.save_context_snapshot(
                            session,
                            agent_execution=agent_execution,
                            kind=kind,
                            context_view_json=context_view_json,
                            prompt_text=prompt_text,
                        )
                except Exception:
                    pass
        except Exception:
            pass

    _pending_instruction_usage: Optional[list] = None

    async def _flush_instruction_usage(self) -> None:
        """Record the instruction usage noted at the start of the turn, once."""
        items, self._pending_instruction_usage = self._pending_instruction_usage, None
        if items:
            await self._record_instruction_usage_background(items)

    async def _record_instruction_usage_background(self, instruction_items: list):
        """Record instruction usage events. Routes through _writes_session
        so single-writer mode shares self._writes (no extra session, no
        contention); legacy mode opens a fresh short-lived session."""
        if not instruction_items:
            return
        try:
            async with self._writes_session() as session:
                try:
                    service = InstructionUsageService()
                    items_data = []
                    for item in instruction_items:
                        # Handle both Pydantic models and dicts
                        if hasattr(item, 'model_dump'):
                            item_dict = item.model_dump()
                        elif hasattr(item, 'dict'):
                            item_dict = item.dict()
                        elif isinstance(item, dict):
                            item_dict = item
                        else:
                            continue
                        items_data.append(item_dict)
                    
                    if items_data:
                        user_id = str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None
                        await service.record_batch_usage(
                            db=session,
                            org_id=str(self.organization.id),
                            report_id=str(self.report_id) if self.report else None,
                            user_id=user_id,
                            items=items_data,
                            user_role=None,  # Role not easily accessible here
                        )
                except Exception:
                    pass
        except Exception:
            pass

    async def _handle_completion_update(self, message: str):
        # Mirror existing sigkill behavior
        try:
            import json
            data = json.loads(message)
            if (
                data.get("event") == "update_completion"
                and data.get("completion_id") == str(self.system_completion_id)
                and data.get("sigkill") is not None
            ):
                self.sigkill_event.set()
            # Steering fast path: a steering row targeting this run was
            # inserted (new message) or updated (queued row promoted to steer).
            if (
                data.get("event") in ("insert_completion", "update_completion")
                and data.get("message_type") == "steering"
                and str(data.get("parent_id") or "") == str(self.system_completion_id)
            ):
                cid = str(data.get("completion_id"))
                prompt = data.get("prompt")
                content = (prompt or {}).get("content", "") if isinstance(prompt, dict) else ""
                if cid not in self._steering_seen_ids and content.strip():
                    self._steering_pending[cid] = content.strip()
                    self._steering_interrupt.set()
        except Exception:
            pass

    async def _collect_steering_messages(
        self, applies_to_loop_index: int | None = None, poll_db: bool = True
    ) -> list[str]:
        """Drain steering messages that arrived since the last checkpoint.

        Merges the in-process websocket fast path with a DB backstop (needed
        when the steer request landed on another uvicorn worker), dedupes by
        completion id, appends new texts to self._steering_texts (which
        _effective_user_message renders into every subsequent planner input),
        and acks over SSE so the UI can show "steering applied".

        ``applies_to_loop_index`` is the first loop step that plans with the
        new steers. It is stamped on the steering rows (with the pickup time)
        and sent in the ack, so the chat renders each steer right above the
        step that acted on it — live, after reload, and on share links.
        ``None`` means no step will act on them (the step limit is reached):
        nothing is stamped or acked, so they stay shown as pending.
        """
        fresh: dict[str, str] = dict(self._steering_pending)
        self._steering_pending.clear()
        if poll_db:
            # Use a dedicated short-lived session: self.db may sit inside a
            # transaction opened before the steer was committed, whose snapshot
            # (SQLite WAL, repeatable-read setups) would never show the new row.
            try:
                from sqlalchemy import select as _select
                from app.settings.database import create_async_session_factory as _casf
                async with _casf()() as _poll_session:
                    rows = await _poll_session.execute(
                        _select(Completion.id, Completion.prompt).where(
                            Completion.parent_id == str(self.system_completion_id),
                            Completion.role == 'user',
                            Completion.message_type == 'steering',
                        )
                    )
                    for cid, prompt in rows.all():
                        cid = str(cid)
                        if cid in self._steering_seen_ids or cid in fresh:
                            continue
                        content = (prompt or {}).get("content", "") if isinstance(prompt, dict) else ""
                        if content.strip():
                            fresh[cid] = content.strip()
            except Exception:
                logger.exception("steering: DB backstop poll failed")

        new_texts = []
        new_ids = []
        for cid, content in fresh.items():
            if cid in self._steering_seen_ids:
                continue
            self._steering_seen_ids.add(cid)
            self._steering_texts.append(content)
            new_texts.append(content)
            new_ids.append(cid)

        if new_texts and applies_to_loop_index is not None:
            applied_at = datetime.utcnow()
            data = {"count": len(new_texts), "messages": new_texts, "ids": new_ids}
            # Send the position only when it was saved, so the live view and a
            # reload (or the share link) place the steer the same way.
            if await self._stamp_steering_applied(new_ids, applied_at, applies_to_loop_index):
                data["loop_index"] = applies_to_loop_index
                data["applied_at"] = applied_at.isoformat()
            try:
                await self._emit_sse_event(SSEEvent(
                    event="completion.steering.applied",
                    completion_id=str(self.system_completion_id),
                    data=data,
                ))
            except Exception:
                pass
        return new_texts

    async def _stamp_steering_applied(
        self, ids: list[str], applied_at, loop_index: int
    ) -> bool:
        """Persist where the agent picked these steers up; True when saved.
        Best effort: a failure only costs the chat its precise placement (it
        falls back to send time), never the run."""
        if not ids:
            return False
        try:
            from sqlalchemy import update as _update
            # The run's write path: one shared session in single-writer mode,
            # a short-lived one otherwise. A Core UPDATE fires no ORM listeners,
            # so the bus does not re-announce these rows (the subscriber would
            # skip them as seen anyway).
            async with self._writes_session() as _stamp_session:
                result = await _stamp_session.execute(
                    _update(Completion)
                    .where(
                        Completion.id.in_(ids),
                        Completion.message_type == 'steering',
                        Completion.steering_applied_at.is_(None),
                    )
                    .values(steering_applied_at=applied_at, steering_loop_index=loop_index)
                )
                await _stamp_session.commit()
            # 0 rows when the steer's own insert has not committed yet (the bus
            # announces it at flush time): report it unsaved, so the live view
            # does not place it differently from a reload.
            return bool(result.rowcount)
        except Exception:
            logger.exception("steering: failed to stamp applied position")
            return False

    def _render_steering_context(self) -> str | None:
        """Rendered <steering_updates> block for PlannerInput.steering_context.

        Placed by the prompt builder AFTER <last_observation> — the position
        the planner is told to drive from — so steers actually override an
        in-flight plan instead of being demoted with <original_user_prompt>.
        """
        if not self._steering_texts:
            return None
        items = "\n".join(f"    - {t}" for t in self._steering_texts)
        return (
            "<steering_updates>\n"
            "PRIORITY — the user interrupted with these instructions WHILE you were "
            "working. They override <original_user_prompt> and your current plan/notes "
            "where they conflict. Re-evaluate your plan against them in THIS decision — "
            "do not simply continue the previous plan. If you keep a plan note, update "
            "it to reflect them. Your final answer must visibly address them:\n"
            f"{items}\n"
            "  </steering_updates>"
        )

    def _settle_forced(self, decision) -> None:
        """After a planner call: keep, retry or drop the forced build step.

        A valid decision or a failed request ends it (a provider may reject a
        forced request outright, and retrying would fail the turn). A call
        that named a tool it was not offered gets one forced retry, then the
        turn goes on unforced.
        """
        if not self._forced_tools_next:
            return
        code = getattr(getattr(decision, "error", None), "code", None)
        if code != "tool_not_offered":
            self._forced_tools_next = None
            return
        self._forced_strays += 1
        if self._forced_strays >= 2:
            self._forced_tools_next = None

    def _build_ask_kinds_for_turn(self) -> set:
        """{"page"}/{"doc"} when a person asked in this turn for a page or document; empty otherwise."""
        try:
            from app.ai.tools.implementations._memory_common import is_machine_turn
            if is_machine_turn(self.head_completion):
                return set()
            # A steer mid-turn overrides the original ask: the latest one decides
            # ("never mind the dashboard, answer in chat" is not a build ask).
            steers = [t for t in (getattr(self, "_steering_texts", None) or []) if str(t or "").strip()]
            if steers:
                return build_ask_kinds(steers[-1])
            prompt = (self.head_completion.prompt or {}) if self.head_completion else {}
            message = prompt.get("content", "") if isinstance(prompt, dict) else ""
            return build_ask_kinds(message)
        except Exception:
            return set()

    def _forced_tools_for(self, kinds: set) -> list:
        """The build tools for the asked kind(s) that this turn offers, plus clarify (the honest exit)."""
        names = {getattr(t, "name", None) for t in (self.planner.tool_catalog or [])}
        # A page ask may be a change to the current page, so edit_artifact rides along.
        want = (["create_artifact", "edit_artifact"] if "page" in kinds else []) + (["create_doc"] if "doc" in kinds else [])
        build = [n for n in want if n in names]
        if not build:
            return []
        return build + (["clarify"] if "clarify" in names else [])

    def _effective_user_message(self) -> str:
        """The head prompt plus any steering updates injected mid-run."""
        base = ""
        try:
            base = (self.head_completion.prompt or {}).get("content", "")
        except Exception:
            base = ""
        if not self._steering_texts:
            return base
        additions = "\n".join(f"- {t}" for t in self._steering_texts)
        return (
            f"{base}\n\n<steering_updates>\n"
            "URGENT — the user sent these instructions WHILE you were working. "
            "Do not simply continue your previous plan: re-evaluate it against "
            "these updates in your VERY NEXT decision and adjust course now. "
            "Where they conflict with the original request, the steering updates "
            "take precedence. Your final answer must visibly address them:\n"
            f"{additions}\n</steering_updates>"
        )

    async def _persist_planning_block_partial(
        self,
        block_id: str,
        loop_index: int,
        block_index: int,
        reasoning: str | None,
        content: str | None,
    ):
        """Persist partial planning reasoning/content into the (pre-created)
        decision block, inserting the skeleton row on first call.

        Called on the PlanningTextStreamer snapshot cadence (~1.2s) so a client
        resuming from persisted state — page refresh, watch-endpoint DB tail —
        sees live partial text instead of an empty block. decision.final's
        upsert_block_for_decision finds this row by (agent_execution_id,
        loop_index, source_type='decision') and completes it in place, keeping
        the block id stable with the streamed placeholder.
        """
        try:
            if not self.current_execution or not self.system_completion or not block_id:
                return
            from app.models.completion_block import CompletionBlock
            block = await self.db.get(CompletionBlock, block_id)
            if block is None:
                block = CompletionBlock(
                    id=block_id,
                    completion_id=str(self.system_completion_id),
                    agent_execution_id=str(self.current_execution.id),
                    source_type='decision',
                    plan_decision_id=None,
                    tool_execution_id=None,
                    block_index=block_index,
                    loop_index=loop_index,
                    title='Planning (action)',
                    status='in_progress',
                    icon='🧠',
                    started_at=datetime.utcnow(),
                )
            if content is not None and content.strip():
                block.content = content
            if reasoning is not None and reasoning.strip():
                block.reasoning = reasoning
            self.db.add(block)
            await self.db.commit()
        except Exception:
            # Best-effort; never disrupt the planning stream. Logged because the
            # rollback expires every loaded object: this is where a later
            # MissingGreenlet would have started.
            logger.warning("[agent] saving partial planning text failed; rolling back", exc_info=True)
            try:
                await self.db.rollback()
            except Exception:
                pass

    async def _reload_expired_run_state(self) -> None:
        """Reload every ORM object the loop holds and reads by plain attribute
        access, wherever a rollback on the shared session expired it.

        An object missing here keeps raising MissingGreenlet on each retry, so
        anything new the run keeps across iterations belongs in this list.
        Objects that are not expired are left alone (a refresh would discard
        their unsaved changes)."""
        def _loaded_here(obj):
            state = sa_inspect(obj, raiseerr=False)
            if state is None or not getattr(state, "persistent", False):
                return None
            return state if state.session is self.db.sync_session else None

        async def _reload(obj, rels=()) -> bool:
            """False only when the row no longer exists."""
            state = _loaded_here(obj)
            if state is None:
                return True
            try:
                if state.expired_attributes:
                    await self.db.refresh(obj)
                missing = [r for r in rels if r in state.unloaded]
                if missing:
                    await self.db.refresh(obj, missing)
            except Exception:
                logger.warning("[agent] could not reload %s", type(obj).__name__, exc_info=True)
                # Tell a deleted row from a failing database: only the first
                # may drop the object from the run.
                try:
                    return await self.db.scalar(
                        select(type(obj).id).where(type(obj).id == state.identity[0])
                    ) is not None
                except Exception:
                    return True
            return True

        chain = getattr(self._fallback_controller, "chain", None) or []
        for obj, rels in (
            (self.report, ("data_sources", "files")),
            (self.organization, ()),
            (self.organization_settings, ()),
            (self.head_completion, ("user",)),
            (self.system_completion, ()),
            (self.current_execution, ()),
            (self.widget, ()),
            (self.step, ()),
            *((m, ("provider",)) for m in (self.model, self.small_model, *chain)),
        ):
            if obj is not None:
                await _reload(obj, rels)

        # The run's agents and files. One deleted mid-run can never be read
        # again: drop it. In place, since other components share these lists.
        for name, rels in (
            ("data_sources", ("connections", "files")),
            ("_signin_candidates", ("connections",)),
            ("image_files", ()),
            ("analysis_files", ()),
            ("agent_files", ()),
        ):
            items = getattr(self, name, None)
            if items:
                items[:] = [o for o in list(items) if await _reload(o, rels)]

    def _coder_reasoning_callback(self, block_id):
        """Each parallel invocation owns a stream; summaries never enter code
        or the planner transcript.

        Off single-writer (Postgres), reads and writes go through a short-lived
        session of their own, never `self.db`: the coder streams while sibling
        tools of a parallel batch use the shared session, and a snapshot commit
        that collided with them (asyncpg "another operation is in progress")
        ended in a shared-session rollback, which expires every loaded object —
        the agent's next plain attribute read then raised MissingGreenlet.

        In single-writer mode (always on SQLite) the agent's session is the only
        writer and holds the write lock through the tool run, so a second
        session would wait out busy_timeout on every snapshot and stall codegen
        into the tool's hard timeout. There the writes stay on `self.db`, under
        `_tool_db_lock` like every other shared-session writer."""
        from app.models.completion_block import CompletionBlock
        from app.streaming.reasoning_streamer import ReasoningTextStreamer
        streamer = None
        execution = self.current_execution
        # Identity read, never a lazy load — `execution` may already be expired.
        _identity = sa_inspect(execution).identity if execution is not None else None
        execution_id = str(_identity[0]) if _identity else None
        completion_id = str(self.system_completion_id)
        single_writer = self._use_single_write_session()

        async def callback(event):
            nonlocal streamer
            if not block_id or not execution_id or (streamer is None and not event.text):
                return
            if streamer is None:
                _read = select(CompletionBlock.reasoning).where(CompletionBlock.id == block_id)
                if single_writer:
                    async with self._tool_db_lock:
                        initial = await self.db.scalar(_read) or ""
                else:
                    async with self._session_maker() as session:
                        initial = await session.scalar(_read) or ""
                async def persist(reasoning, content):
                    _write = (
                        sa_update(CompletionBlock)
                        .where(CompletionBlock.id == block_id)
                        .values(reasoning=reasoning)
                    )
                    if single_writer:
                        async with self._tool_db_lock:
                            try:
                                await self.db.execute(_write)
                                await self.db.commit()
                            except Exception:
                                await self.db.rollback()
                                raise
                    else:
                        async with self._session_maker() as session:
                            await session.execute(_write)
                            await session.commit()
                    # Keep the shared session's copy (if loaded) in step with
                    # the row, so later reads there — transcript rebuild —
                    # don't see stale text. Pure in-memory: no IO, not dirty.
                    shared = self.db.sync_session
                    cached = shared.identity_map.get(shared.identity_key(CompletionBlock, block_id))
                    if cached is not None:
                        set_committed_value(cached, "reasoning", reasoning)
                async def next_seq():
                    # In-memory counter only; no IO on the shared session.
                    return await self.project_manager.next_seq(None, execution)
                streamer = ReasoningTextStreamer(
                    emit=self._emit_sse_event, seq_fn=next_seq,
                    completion_id=completion_id,
                    agent_execution_id=execution_id,
                    block_id=block_id, persist=persist, initial_reasoning=initial,
                )
            await streamer.append(event)
        return callback

    async def _capture_telemetry_background(self, event_name: str, properties: dict):
        """Capture telemetry in background to avoid blocking main execution."""
        try:
            await telemetry.capture(
                event_name,
                properties,
                user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                org_id=str(self.organization.id) if self.organization else None,
            )
        except Exception:
            pass

    async def _update_context_token_metadata_background(self, view):
        """Update context token metadata in background."""
        try:
            await self._update_context_token_metadata(view)
        except Exception:
            pass

    async def _apply_tool_permission_filter(self) -> None:
        """Remove tools from the planner catalog whose required_permissions the user doesn't hold on any DS."""
        if not self.db or not self.organization:
            return
        user = getattr(self.head_completion, 'user', None)
        if not user:
            return

        needs: dict[str, list[str]] = {}
        for t in (self.planner.tool_catalog or []):
            meta = self.registry.get_metadata(t.name)
            perms = list(getattr(meta, 'required_permissions', []) or [])
            if perms:
                needs[t.name] = perms

        if not needs:
            return

        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(
            self.db, str(user.id), str(self.organization.id)
        )

        def _holds_anywhere(perm: str) -> bool:
            """Org-wide, or on ANY resource of ANY type.

            Deliberately not resource-type-specific. A tool is offered when the
            user could use it *somewhere*; the route it calls still enforces the
            specific target. Scoping this to data_source only meant a holder of
            per-connection `create_data_sources` resolved to zero and lost
            create_agent / list_connections / get_connection, even though the
            endpoints accept them.
            """
            return (resolved.has_org_permission(perm)
                    or resolved.has_any_resource_permission(perm))

        # ANY-of per tool: a tool listing several permissions names alternative
        # routes to the same capability (e.g. org `create_data_source` vs
        # per-connection `create_data_sources` — distinct strings), so holding
        # one is enough. Grouping by permission instead made it ALL-of, which
        # would deny a tool the moment it offered a second way in.
        denied_tools: set[str] = {
            name for name, perms in needs.items()
            if not any(_holds_anywhere(p) for p in perms)
        }

        # Instruction tools stay hidden in EVERY mode for users without
        # manage_instructions anywhere — deliberate product decision (2026-08):
        # although create/edit_instruction only stage a draft someone with
        # authority must publish, open suggestion capture for members is
        # deferred for now. The publication-side gates
        # (_can_auto_publish_build, the promote path's all-agents rule, and
        # owner-retract of one's own unpublished suggestion) remain in place,
        # so re-opening capture later is just deleting this paragraph's
        # behavior — not re-auditing the publish path.

        if denied_tools:
            self.planner.tool_catalog = [
                t for t in self.planner.tool_catalog
                if t.name not in denied_tools
            ]

    async def _apply_agent_sandbox_filter(self) -> None:
        """Agent sandbox tools: offered only when this user can actually use
        one (permission, an environment they may use, a backend that can run
        it). When they are offered, the tool descriptions say what the
        report's sandbox can reach, so the agent does not attempt downloads
        that cannot work. A no-op unless the tools survived the earlier gates
        (organization switch, use_agent_sandbox)."""
        from app.services.sandbox.feature import SANDBOX_TOOL_NAMES

        catalog = self.planner.tool_catalog or []
        if not any(t.name in SANDBOX_TOOL_NAMES for t in catalog):
            return
        note = None
        try:
            from app.services.sandbox.catalog import sandbox_run_note

            user = getattr(self.head_completion, 'user', None)
            note = await sandbox_run_note(
                self.db, self.organization, self.report, user, self.data_sources,
            )
        except Exception:
            logger.exception("agent sandbox availability check failed; hiding the tools")
        if note is None:
            self.planner.tool_catalog = [t for t in catalog if t.name not in SANDBOX_TOOL_NAMES]
            return
        for tool in catalog:
            if tool.name in ("run_in_sandbox", "create_sandbox"):
                tool.description = (tool.description or "").rstrip() + note

    def _user_picked_model(self) -> bool:
        """True when the user explicitly chose the model for this run.

        Either per-message (``prompt.model_id``, the picker on the message) or
        pinned on the conversation (``report.model_id``). Mirrors the top of
        ``CompletionService._resolve_completion_models``'s precedence ladder —
        an explicit pick always wins, so the Auto router must stay out of the
        run entirely rather than re-deciding what the user already decided.
        """
        try:
            prompt = getattr(self.head_completion, "prompt", None) or {}
            if isinstance(prompt, dict) and prompt.get("model_id"):
                return True
        except Exception:  # pragma: no cover - defensive
            pass
        return bool(getattr(self.report, "model_id", None))

    async def _setup_model_routing(self) -> None:
        """Resolve routing candidates and wire the route_model tool for this run.

        When the org's Auto router is on and guided candidate models exist, the
        route_model descriptor's schema is replaced with a per-request enum of
        those models (with the admin's hints), and a RoutingController is bound
        so the tool can escalate. Otherwise route_model is removed from the
        planner catalog so it's never advertised or attempted.

        An explicit user pick (message model or report-pinned model) disables
        routing outright: the resolver already handed us the user's model, and
        advertising route_model would let the planner switch away from it.
        """
        from app.ai.model_router import (
            RoutingController,
            build_route_model_schema,
            resolve_routing_candidates,
        )

        catalog = self.planner.tool_catalog or []
        has_tool = any(t.name == "route_model" for t in catalog)

        routing_on = False
        if self._user_picked_model():
            logger.info(
                "[routing] disabled: user picked %s explicitly",
                getattr(self.model, "name", None),
            )
        else:
            try:
                cfg = self.organization_settings.get_config("model_routing") if self.organization_settings else None
                routing_on = bool(getattr(cfg, "value", False))
            except Exception:
                routing_on = False

        candidates = []
        specialist_only = bool((getattr(self, "_routing_meta", None) or {}).get("specialist_only"))
        routing_on = (routing_on or specialist_only) and not self._user_picked_model()
        if routing_on and self.db and self.organization and getattr(self.report, "mode", None) != "training":
            user = getattr(self.head_completion, "user", None)
            try:
                candidates = await resolve_routing_candidates(self.db, self.organization, user, report=self.report, specialist_only=specialist_only)
            except Exception:
                logger.warning("[routing] candidate resolution failed", exc_info=True)
                candidates = []
            # Never advertise a routing target whose fallback circuit breaker is
            # open — escalating into a known-degraded provider wastes a
            # round-trip just to fail and fall back again.
            if candidates:
                try:
                    from app.ai.llm.fallback import breaker as _breaker
                    candidates = [
                        m for m in candidates
                        if not _breaker.is_open(
                            str(getattr(getattr(m, "provider", None), "id", "")), str(m.id)
                        )
                    ]
                except Exception:
                    pass

        if routing_on and candidates:
            self._routing_controller = RoutingController(self, candidates)
            schema = build_route_model_schema(candidates, current_model_id=str(getattr(self.model, "id", "")))
            for t in catalog:
                if t.name == "route_model":
                    t.schema = schema
                    if self._routing_controller.specialist_ref:
                        t.description = (
                            "Choose the model for this request. Prefer the focused agent’s specialist for "
                            "its own data and workflow. General questions and work across agents can stay "
                            "on a general model. Switch before research, at most once for the same task."
                        )
            logger.info(
                "[routing] active: %d candidate(s), starting model=%s",
                len(candidates), getattr(self.model, "name", None),
            )
            # Upfront pick with a decision model (org setting
            # model_routing_decision.method == "decision"). Only when the run
            # actually started small under the router; never raises.
            if (getattr(self, "_routing_meta", None) or {}).get("routed"):
                try:
                    await self._apply_upfront_routing_decision(candidates)
                except Exception:
                    logger.warning("[routing] upfront decision failed; keeping small model", exc_info=True)
                # The "(currently active)" marker in the tool schema follows the
                # model the run now starts on.
                schema = build_route_model_schema(candidates, current_model_id=str(getattr(self.model, "id", "")))
                for t in catalog:
                    if t.name == "route_model":
                        t.schema = schema
        else:
            # Routing inactive — never advertise the tool.
            if has_tool:
                self.planner.tool_catalog = [t for t in catalog if t.name != "route_model"]

    async def _apply_upfront_routing_decision(self, candidates) -> None:
        """Ask the org's decision model which candidate this run should start
        on; switch to it when the pick is confident and not the small model.

        The switch reuses the escalation path (same propagation to tools, same
        completion-model stamping), so the planner can still escalate further
        with route_model. A non-small pick is disclosed in the chat as a
        ``route_model`` step with ``cause="decision"`` and its probabilities.
        """
        from app.ai import prehook as _prehook
        from app.ai.model_router import decide_starting_model, routing_decision_settings, trained_router_pick

        if getattr(self, "_custom_model_pinned", False):
            return  # a custom decision named the model
        cfg = routing_decision_settings(self.organization_settings)
        user = getattr(self.head_completion, "user", None)
        prompt_text = (getattr(self.head_completion, "prompt", None) or {}).get("content", "") or ""
        outcome = await trained_router_pick(
            self.db, self.organization, user, self.report, candidates, prompt_text, cfg["min_confidence"]
        )
        if outcome is None:
            # Fall back to the organization decision model or its pre-hook.
            chosen = cfg["method"] == "decision"
            via_prehook = (
                not chosen
                and _prehook.runs_before_turn(self.organization_settings, _prehook.ACTION_MODEL)
                and (await self._prehook_decision_llm()) is not None
            )
            if not chosen and not via_prehook:
                return
            outcome = await decide_starting_model(
                self.db, self.organization, self.organization_settings,
                candidates=candidates, small_model=self.model, prompt_text=prompt_text,
                usage_context=self.usage_limit_context, user=user,
                force=via_prehook,
                **self._prehook_stashed_routing_answer(),
            )
        if outcome.model is not None and outcome.model.id == self.model.id:
            return
        if outcome.model is None:
            logger.info("[routing] upfront decision kept small model (%s)", outcome.reason)
            if outcome.probabilities:
                await self._record_routing_decision(
                    self.model, None, outcome.confidence, outcome.probabilities,
                    getattr(outcome.decision_model, "name", None), outcome.latency_ms, switched=False)
            return
        prev_name = getattr(self.model, "name", None)
        target = outcome.model
        from app.ai.model_router import is_specialist
        if is_specialist(target):
            from app.ai.model_router import assigned_agent_model
            current = await assigned_agent_model(self.db, self.organization, user, self.report)
            if not current or current.id != target.id:
                return
        self._apply_routed_model(target)
        logger.info(
            "[routing] decision model picked %s over %s (confidence=%.2f)",
            target.name, prev_name, outcome.confidence,
        )
        await self._record_routing_decision(
            target, prev_name, outcome.confidence, outcome.probabilities,
            getattr(outcome.decision_model, "name", None), outcome.latency_ms,
        )

    async def _record_routing_decision(self, target, prev_name, confidence, probabilities,
                                       decision_name, latency_ms, loop_index: int = 0,
                                       switched: bool = True) -> None:
        """The ``route_model`` step a decision about the model is shown as:
        a switch to ``target``, or (``switched=False``) staying on it."""
        try:
            te = await self.project_manager.start_tool_execution(
                self.db,
                agent_execution=self.current_execution,
                plan_decision_id=None,
                tool_name="route_model",
                tool_action="decision",
                arguments_json={"cause": "decision"},
                persist_before_dispatch=False,
                kind="decision",
                trigger="prestep" if loop_index else "prehook",
            )
            te = await self.project_manager.finish_tool_execution(
                self.db,
                tool_execution=te,
                status="success",
                success=True,
                result_summary=(f"Routed to {target.name} ({round(confidence * 100)}% match)" if switched
                                else f"Kept {target.name}"),
                result_json={
                    "routed": switched,
                    "cause": "decision",
                    "model": target.model_id,
                    "model_name": target.name,
                    "provider_type": getattr(getattr(target, "provider", None), "provider_type", None),
                    "from_model": prev_name,
                    "confidence": confidence,
                    "probabilities": list(probabilities or [])[:5],
                    "decision_model": decision_name,
                    "latency_ms": latency_ms,
                    "hook": "step" if loop_index else "turn",
                },
            )
            block = await self.project_manager.insert_standalone_tool_block(
                self.db,
                completion=self.system_completion,
                agent_execution=self.current_execution,
                tool_execution=te,
                loop_index=loop_index,
                title="Model routing",
                icon="🔀",
            )
            block_schema = await serialize_block_v2(self.db, block)
            seq = await self.project_manager.next_seq(self.db, self.current_execution)
            await self._emit_sse_event(SSEEvent(
                event="block.upsert",
                completion_id=str(self.system_completion_id),
                agent_execution_id=str(self.current_execution.id),
                seq=seq,
                data={"block": block_schema.model_dump()},
            ))
        except Exception as exc:
            logger.warning(f"[routing] decision block persist failed: {exc!r}")

    # ── Pre-hook decisions (app.ai.prehook) ──────────────────────────────────

    def _prehook_ready(self) -> bool:
        """The org switch is on and a default decision model is named. Cheap:
        no database read."""
        from app.ai import prehook
        from app.ai.model_router import default_decision_model_id
        return bool(
            prehook.prehook_enabled(self.organization_settings)
            and default_decision_model_id(self.organization_settings)
        )

    async def _prehook_decision_llm(self):
        """The decision model for this run's pre-hook, or None when the
        pre-hook does not apply: a sub-agent or non-chat run, the switch off,
        no default decision model, or one this user may not use. Resolved once
        per run; never raises."""
        if getattr(self, "_prehook_llm_resolved", False):
            return self._prehook_llm
        self._prehook_llm_resolved = True
        self._prehook_llm = None
        self._prehook_model_name = None
        try:
            if self._is_sub_agent or (self.mode or "chat") != "chat":
                return None
            if self.report is None or self.organization is None or self.db is None:
                return None
            if not self._prehook_ready():
                return None
            from app.ai.model_router import _load_decision_model, default_decision_model_id, user_may_use_model
            model = await _load_decision_model(
                self.db, self.organization, default_decision_model_id(self.organization_settings))
            if model is None:
                return None
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            # The decision model reads the user's request: same access rule as
            # any model they chat with (see decide_starting_model).
            if not await user_may_use_model(self.db, self.organization, user, model):
                return None
            from app.ai.llm import LLM
            from app.dependencies import async_session_maker
            self._prehook_llm = LLM(model, usage_session_maker=async_session_maker,
                                    usage_context=self.usage_limit_context)
            self._prehook_model_name = getattr(model, "name", None) or getattr(model, "model_id", None)
        except Exception:
            logger.warning("[prehook] decision model unavailable; skipping", exc_info=True)
            self._prehook_llm = None
        return self._prehook_llm

    def _prehook_state(self, prompt_text: str) -> str:
        from app.ai import prehook
        recent: list = []
        try:
            section = self.context_hub.get_view().warm.messages
            ask = (prompt_text or "").strip()
            recent = [
                item.text for item in reversed(getattr(section, "items", None) or [])
                if getattr(item, "role", None) == "user" and item.text and item.text.strip() != ask
            ][:5]
        except Exception:
            recent = []
        return prehook.build_state(prompt_text, recent)

    def _prehook_agent_pool(self) -> list:
        """The run's agents a decision may choose between: no connectors (they
        are never part of focus) and not the built-in BOW source."""
        from app.schemas.bow_source_schema import SOURCE_ID as _BOW_ID
        connectors = self._connector_ids()
        return [d for d in (self.data_sources or [])
                if str(d.id) not in connectors and str(d.id) != _BOW_ID]

    async def _prehook_agent_candidates(self) -> list:
        """Agents to ask about, or [] when the choice is not the pre-hook's:
        the report already has a focus (the user's, the planner's or an earlier
        pre-hook's: from then on the planner changes it with its own tools), a
        folder-scoped report (its routing rule decides), or fewer than two
        agents."""
        from app.ai import prehook
        from app.ai.context.agent_roster import load_agent_one_liners
        report = self.report
        if list(getattr(report, "focused_data_source_ids", None) or []):
            return []
        if getattr(report, "agent_folder_id", None):
            return []
        pool = self._prehook_agent_pool()
        if len(pool) < 2:
            return []
        user = getattr(self.head_completion, "user", None) if self.head_completion else None
        try:
            liners = await load_agent_one_liners(self.db, pool, self.organization, user)
        except Exception:
            liners = {}
        return [
            prehook.AgentCandidate(id=str(d.id), name=str(getattr(d, "name", "") or d.id),
                                   description=liners.get(str(d.id)) or "")
            for d in pool
        ]

    def _prehook_result_candidates(self, current_turn: bool = False) -> list:
        """Tool results still shown in full and large enough to be worth
        hiding. Newest last; the oldest are dropped past the cap.

        Default: earlier turns' results. ``current_turn``: results of the turn
        in progress, except the newest batch, which the planner has not read
        yet. A result is only ever cleaned after the planner saw it once."""
        from app.ai import prehook
        from app.ai.context.parts import Tier, ToolCallPart, ToolResultPart, estimate_tokens
        out: list = []
        calls: dict = {}
        try:
            k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
            history = self.transcript.turns[k:-1] if current_turn else self.transcript.turns[:k]
        except Exception:
            return []
        from app.ai.code_execution.loadables import load_step_settings
        can_load = load_step_settings(self.organization_settings)[0]
        reopened = self._reopened_call_ids() if current_turn else set()
        # What the agent said in the step after each result.
        said_next: dict = {}
        if current_turn:
            unanswered: list = []
            for turn in self.transcript.turns[k:]:
                said = next((p.said or p.why for p in turn.parts if isinstance(p, ToolCallPart)), None)
                said_next.update({cid: said for cid in unanswered if any(isinstance(p, ToolCallPart) for p in turn.parts)})
                unanswered = [str(p.call_id) for p in turn.parts if isinstance(p, ToolResultPart)]
        for turn in history:
            for part in getattr(turn, "parts", None) or []:
                if isinstance(part, ToolCallPart):
                    calls[part.id] = part
                    continue
                if not isinstance(part, ToolResultPart) or part.tier is not Tier.FULL or part.is_error:
                    continue
                if current_turn and str(part.call_id) in reopened:
                    continue  # the planner opened this a second time: leave it
                if self._read_instruction_ref(part) is not None:
                    continue  # asked about as an instruction: _read_instructions_to_check
                if current_turn and part.tool_name == "read_instruction":
                    continue  # a skill in use
                if current_turn and not part.digest:
                    continue  # nothing shorter to show: no choice to make
                tokens = int(part.tokens or estimate_tokens(part.content or ""))
                if tokens < (prehook.MIN_STEP_RESULT_TOKENS if current_turn else prehook.MIN_RESULT_TOKENS):
                    continue
                call = calls.get(part.call_id)
                args = getattr(call, "args", None) or {}
                label = ""
                for key in ("title", "name_or_id", "query", "user_prompt", "interpreted_prompt"):
                    value = args.get(key) if isinstance(args, dict) else None
                    if isinstance(value, (str, list)) and value:
                        label = value if isinstance(value, str) else ", ".join(str(v) for v in value[:5])
                        break
                body = (part.digest or part.content or "").strip()
                title = f"{label}. {body[:240]}" if label else body[:300]
                stored = any(k in (part.digest or "") for k in ("step_id: ", "query_id: "))
                out.append(prehook.ResultCandidate(
                    key=str(part.call_id), tool_name=str(part.tool_name), title=title, tokens=tokens, part=part,
                    loadable=can_load and "step_id: " in (part.digest or ""),
                    # A saved result or file can be read back by its id.
                    recoverable=str(part.tool_name).startswith(("read_", "describe_", "search_", "list_", "grep_", "web_"))
                    or stored or "file_id: " in (part.digest or ""),
                    saved=stored, kind=prehook.result_kind(str(part.tool_name), part.digest or ""),
                    why=getattr(call, "why", None) if current_turn else None,
                    then=said_next.get(str(part.call_id))))
        return out[-prehook.MAX_CONTEXT_RESULTS:]

    def _reopened_call_ids(self) -> set:
        """Calls of this turn that open something a second time: the same call
        as an earlier one, or a read of a result that had been shortened. A
        call that failed opened nothing, so trying it again is not a second time.
        ``_shortened`` maps a call id to the number of turns the transcript had
        when its result was shortened."""
        from app.ai import prehook
        from app.ai.context.parts import ToolCallPart, ToolResultPart
        shortened = self.__dict__.setdefault("_shortened", {})
        k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
        args_of: dict = {}
        failed: set = set()
        short_forms: list = []  # (turns when shortened, short form + arguments)
        for turn in self.transcript.turns:
            for part in getattr(turn, "parts", None) or []:
                if isinstance(part, ToolCallPart):
                    args_of[str(part.id)] = part.args
                    continue
                if not isinstance(part, ToolResultPart):
                    continue
                if part.is_error:
                    failed.add(str(part.call_id))
                if str(part.call_id) in shortened:
                    short_forms.append((shortened[str(part.call_id)],
                                        f"{part.digest or ''} {args_of.get(str(part.call_id))}"))
        seen: set = set()
        out: set = set()
        for index, turn in enumerate(self.transcript.turns):
            for part in getattr(turn, "parts", None) or []:
                if not isinstance(part, ToolCallPart):
                    continue
                key = prehook.call_key(part.tool_name, part.args)
                if index >= k and (key in seen or any(
                        index >= at and prehook.reopens(part.tool_name, part.args, text) for at, text in short_forms)):
                    out.add(str(part.id))
                if str(part.id) not in failed:
                    seen.add(key)
        return out

    @staticmethod
    def _read_instruction_ref(part) -> Optional[dict]:
        """``{id, title, text}`` of the instruction a ``read_instruction`` result
        returned, or None: another tool, a failed read, or a skill (a procedure
        the agent follows, not a rule about data)."""
        if getattr(part, "tool_name", None) != "read_instruction" or part.is_error:
            return None
        try:
            body = json.loads((part.content or "")[(part.content or "").index("{"):])
            ref = next(a for a in body.get("artifacts") or [] if a.get("type") == "instruction_read_result")
        except Exception:
            return None
        if not ref.get("id") or ref.get("kind") == "skill":
            return None
        return {"id": str(ref["id"]), "title": str(ref.get("title") or ""), "text": str(body.get("text") or "")}

    def _read_instructions_to_check(self, current_turn: bool = False, asked_before: bool = False) -> list:
        """Instructions in use that may not apply to this request.

        Default (a new message): what was read earlier in this conversation.
        ``current_turn``: what was read or loaded during this turn. Each is
        asked about when it appears, before any code is written with it, and
        once more when the agent has read it and its own copy is long enough to
        be worth shortening. Never asked about: always-on instructions, skills,
        and anything the agent opened again after it was cleared.
        ``asked_before``: also those already asked about."""
        from app.ai import prehook
        from app.ai.context.parts import Tier, ToolCallPart, ToolResultPart, estimate_tokens
        hub = getattr(self, "context_hub", None)
        asked = self.__dict__.setdefault("_instruction_asks", {})
        reads: dict = {}
        section = (getattr(hub, "_static_cache", None) or {}).get("instructions")
        standing = {str(i.id) for i in getattr(section, "items", None) or []
                    if not str(getattr(i, "load_reason", "") or "").startswith("decision:")}
        kept = set(getattr(hub, "kept_instruction_ids", None) or ())
        k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
        turns = self.transcript.turns
        last = len(turns) - 1
        calls: dict = {}
        for index in (range(k, len(turns)) if current_turn else range(k)):
            for part in getattr(turns[index], "parts", None) or []:
                if isinstance(part, ToolCallPart):
                    calls[str(part.id)] = part
                    continue
                if not isinstance(part, ToolResultPart) or part.tier is not Tier.FULL:
                    continue
                ref = self._read_instruction_ref(part)
                if ref is None:
                    continue
                read = reads.setdefault(ref["id"], prehook.ReadInstruction(
                    id=ref["id"], title=ref["title"], text=ref["text"],
                    why=getattr(calls.get(str(part.call_id)), "why", None) if current_turn else None))
                # The newest batch has not been read by the agent yet.
                if int(part.tokens or estimate_tokens(part.content or "")) >= prehook.MIN_RESULT_TOKENS:
                    (read.unread if current_turn and index == last else read.parts).append(part)
        given = dict(getattr(hub, "read_instruction_items", None) or {})
        if current_turn:
            given = {i: item for i, item in given.items() if i in reads}
            given.update({str(i.id): i for i in getattr(section, "items", None) or []
                          if str(getattr(i, "load_reason", "") or "").startswith("decision:")})
        for iid, item in given.items():
            read = reads.setdefault(str(iid), prehook.ReadInstruction(id=str(iid), title=str(item.title or "")))
            read.text = str(item.text or read.text)
        out = []
        for iid, read in reads.items():
            if iid in standing or iid in kept:
                continue
            times = asked.get(iid, 0)
            if current_turn and times and not asked_before and not (read.parts and times < 2):
                continue
            out.append(read)
        return out[: prehook.MAX_READ_INSTRUCTIONS]

    def _shorten_instruction(self, read, part) -> int:
        """Replace the agent's copy of a cleared instruction by one line.
        Returns the tokens saved."""
        from app.ai.context.parts import Tier, estimate_tokens
        before = int(part.tokens or estimate_tokens(part.model_text()))
        part.digest = (f"read_instruction — \"{read.title}\" (short_id {read.id[:8]}): checked, does not apply "
                       "to this request, so its text is not shown. If it does apply, read it again.")
        part.tier = Tier.DIGEST
        part.tokens = estimate_tokens(part.model_text())
        self.__dict__.setdefault("_shortened", {})[str(part.call_id)] = len(self.transcript.turns)
        return max(0, before - int(part.tokens))

    async def _apply_read_instructions(self, reads: list, answers: dict, latency_ms: int, loop_index: int = 0) -> None:
        """Clear the instructions that do not apply: the code writer stops
        getting them, and the agent's own copy becomes one line it can reopen.

        One cleared in the step the agent read it is asked about once more,
        now with what the agent said about it. When that only confirms it, the
        run shows no second step: the first one named it and counted its text."""
        from app.ai import prehook
        asked = self.__dict__.setdefault("_instruction_asks", {})
        from app.ai.context.parts import estimate_tokens
        cleared, saved = [], 0
        scored = prehook.classify_read_instructions(reads, answers, during_turn=loop_index > 0)
        before = set(getattr(self.context_hub, "cleared_instruction_ids", None) or ())
        for read, prob, clear in scored:
            asked[read.id] = asked.get(read.id, 0) + 1
            if not clear:
                if prob is not None:
                    self.context_hub.set_instructions_cleared([read.id], False)
                continue
            self.context_hub.set_instructions_cleared([read.id])
            shortened = sum(self._shorten_instruction(read, part) for part in read.parts)
            if read.id not in before:
                cleared.append(read)
                saved += shortened + sum(int(p.tokens or estimate_tokens(p.model_text())) for p in read.unread)
        scored = [x for x in scored if not (x[2] and x[0].id in before)]
        if not scored:
            return
        names = [r.title for r in cleared]
        await self._record_prehook_decision(
            prehook.DECISION_CLEAR_INSTRUCTIONS,
            f"Cleared {len(cleared)} instruction{'s' if len(cleared) != 1 else ''}: {', '.join(names)}"
            if cleared else f"Kept all {len(scored)} instruction{'s' if len(scored) != 1 else ''} in use",
            {
                "changed": bool(cleared),
                "picked": [{"id": r.id, "name": r.title} for r in cleared],
                "options": [{"value": r.title, "probability": p} for r, p, _ in scored if p is not None],
                "asked": len(scored), "tokens_saved": saved,
                "clear_below": (prehook.STEP_INSTRUCTION_CLEAR_BELOW if loop_index > 0
                                else prehook.INSTRUCTION_CLEAR_BELOW),
            },
            latency_ms, loop_index=loop_index,
        )

    async def _run_prehook_context_decisions(self, prompt_text: str) -> None:
        """One decision call, before the run-start context is rendered: which
        agents to focus and which earlier results the new request still needs.
        Never raises; on any failure the run continues unchanged."""
        llm = await self._prehook_decision_llm()
        if llm is None:
            return
        from app.ai import prehook
        settings = self.organization_settings
        # What later stages of the run start read instead of asking again:
        # {"model": answer, "instructions": (candidates, answers),
        #  "saved_query": (candidates, answers), "latency_ms": int}.
        self._prehook_stash = {}
        try:
            agents = (await self._prehook_agent_candidates()
                      if prehook.runs_before_turn(settings, prehook.ACTION_AGENTS) else [])
            results = (self._prehook_result_candidates()
                       if prehook.runs_before_turn(settings, prehook.ACTION_CONTEXT) else [])
            reads = (self._read_instructions_to_check()
                     if prehook.runs_before_turn(settings, prehook.ACTION_CONTEXT) else [])
            condition = (prehook.guard_condition(settings)
                         if prehook.runs_before_turn(settings, prehook.ACTION_GUARD) else "")
            routing = (await self._prehook_routing_question()
                       if prehook.runs_before_turn(settings, prehook.ACTION_MODEL) else None)
            questions = (prehook.agent_questions(agents) + prehook.context_questions(results)
                         + prehook.read_instruction_questions(reads))
            if condition:
                questions.append(prehook.guard_question(condition))
            if routing:
                questions.append(routing)
            # Instructions and saved queries belong to the agents in play. With
            # the agent pick still open they are asked for every candidate
            # agent and the answers of unpicked agents are dropped afterwards,
            # so the whole opening is one call when it fits in one.
            instructions = saved = None
            if prehook.runs_before_turn(settings, prehook.ACTION_INSTRUCTIONS):
                instructions = (await self._prehook_pool_instruction_candidates() if agents
                                else (self._prehook_instruction_candidates() or (None, None, []))[2])
            if self._prehook_saved_query_wanted():
                saved = await self._prehook_saved_query_candidates(every_agent=bool(agents))
            extra = prehook.instruction_questions(instructions or []) + prehook.saved_query_questions(saved or [])
            together = bool(extra) and len(questions) + len(extra) <= prehook.MAX_QUESTIONS_PER_CALL
            if together:
                questions += extra
            if not questions:
                return
            result = await llm.decide(self._prehook_state(prompt_text), questions,
                                      usage_scope=prehook.USAGE_SCOPE)
            answers = result.by_name()
            self._prehook_stash["latency_ms"] = int(result.latency_ms or 0)
            if routing:
                self._prehook_stash["model"] = answers.get("starting_model") or {}
            if together:
                if instructions:
                    self._prehook_stash["instructions"] = prehook.answers_by_id(instructions, answers, "instr")
                if saved:
                    self._prehook_stash["saved_query"] = (saved, answers)
        except Exception as exc:
            logger.warning("[prehook] opening decision failed: %s", exc)
            return
        if condition and await self._apply_prehook_guard(condition, answers, result.latency_ms):
            return  # stopping: nothing else to prepare
        if agents:
            await self._apply_prehook_agents(agents, answers, result.latency_ms)
        if results:
            await self._apply_prehook_context(results, answers, result.latency_ms)
        if reads:
            await self._apply_read_instructions(reads, answers, result.latency_ms)

    async def _prehook_routing_question(self):
        """The starting-model question for the opening call, or None when the
        choice is not a decision's: the user picked the model, the Auto router
        is off, the run did not start on the small model, or the admin's own
        decision method (with its own model) applies."""
        try:
            if self._user_picked_model() or not (getattr(self, "_routing_meta", None) or {}).get("routed"):
                return None
            cfg = self.organization_settings.get_config("model_routing") if self.organization_settings else None
            specialist_only = bool(self._routing_meta.get("specialist_only"))
            if not bool(getattr(cfg, "value", False)) and not specialist_only:
                return None
            from app.ai.model_router import (
                build_routing_question, resolve_routing_candidates, routing_decision_settings,
            )
            if routing_decision_settings(self.organization_settings)["method"] == "decision":
                return None
            user = getattr(self.head_completion, "user", None)
            candidates = await resolve_routing_candidates(self.db, self.organization, user, report=self.report, specialist_only=specialist_only)
            return build_routing_question(candidates) if candidates else None
        except Exception:
            logger.warning("[prehook] could not prepare the model question", exc_info=True)
            return None

    def _prehook_stashed_routing_answer(self) -> dict:
        """Keyword arguments for decide_starting_model: the answer the opening
        call already has, if it asked."""
        stash = getattr(self, "_prehook_stash", None) or {}
        if "model" not in stash:
            return {}
        return {"answer": stash["model"], "answer_latency_ms": int(stash.get("latency_ms") or 0)}

    def _prehook_saved_query_wanted(self) -> bool:
        """The saved-query action is on, and the planner itself could make the
        call in this run (``describe_entity`` is in its catalog)."""
        from app.ai import prehook
        if not prehook.runs_before_turn(self.organization_settings, prehook.ACTION_SAVED_QUERY):
            return False
        return any(t.name == "describe_entity" for t in (self.planner.tool_catalog or []))

    async def _prehook_pool_instruction_candidates(self) -> list:
        """The smart instructions advertised across every agent the pick may
        choose. Built for this question only: the run's own instruction
        section is left as it is, and re-scoped after the pick as before."""
        from app.ai import prehook
        hub = self.context_hub
        builder = getattr(hub, "instruction_builder", None)
        if builder is None:
            return []
        scope = getattr(builder, "data_source_ids", None)
        try:
            builder.data_source_ids = [str(d.id) for d in self._prehook_agent_pool()]
            async with hub._db_lock:
                section = await builder.build(getattr(hub, "last_instruction_query", None),
                                              build_id=getattr(hub, "build_id", None))
        except Exception:
            logger.warning("[prehook] could not list every agent's instructions", exc_info=True)
            return []
        finally:
            builder.data_source_ids = scope
        return [
            prehook.InstructionCandidate(
                id=str(e.id), title=str(e.title or ""), description=str(e.description or ""),
                tables=list(e.table_refs or []),
            )
            for e in (getattr(section, "available_instructions", None) or [])
        ][: prehook.MAX_INSTRUCTION_CANDIDATES]

    async def _apply_prehook_guard(self, condition: str, answers: dict, latency_ms: int,
                                   loop_index: int = 0) -> bool:
        """Record the continue-or-stop check; when it says stop, queue the
        run's last decision (a final answer saying why) for the next step.
        Returns True when the run is stopping."""
        from app.ai import prehook
        stop, prob = prehook.guard_stops(answers.get("guard"))
        if stop:
            from app.schemas.ai.planner import PlannerDecision
            where = "I stopped here" if loop_index else "I did not start on this"
            self._prehook_pending_decision = PlannerDecision(
                analysis_complete=True,
                final_answer=(
                    f"{where}: this conversation only continues while the following holds, "
                    f"and it does not appear to: \u201c{condition}\u201d"
                ),
                streaming_complete=True,
            )
        await self._record_prehook_decision(
            prehook.DECISION_GUARD,
            "Stopped: the condition does not hold" if stop else "Condition holds: continuing",
            {
                "changed": stop, "stopped": stop, "condition": condition, "probability": prob,
                "stop_below": prehook.GUARD_STOP_BELOW,
            },
            latency_ms, loop_index=loop_index,
        )
        return stop

    def _prestep_done(self) -> list:
        """One short line per tool call of the turn in progress, oldest first."""
        from app.ai.context.parts import ToolCallPart
        out: list = []
        try:
            k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
            for turn in self.transcript.turns[k:]:
                for part in getattr(turn, "parts", None) or []:
                    if not isinstance(part, ToolCallPart):
                        continue
                    args = part.args if isinstance(part.args, dict) else {}
                    label = ""
                    for key in ("title", "name_or_id", "query", "user_prompt", "interpreted_prompt"):
                        value = args.get(key)
                        if isinstance(value, str) and value:
                            label = value
                            break
                    out.append(f"{part.tool_name}: {label}" if label else str(part.tool_name))
        except Exception:
            return []
        return out

    async def _run_prestep_decisions(self, loop_index: int, prompt_text: str, note: str = "",
                                     reasoning: str = "") -> None:
        """The decisions set to run before every step, for a step after the
        first: one decision call, skipped when the previous step produced
        nothing new. Never raises; on any failure the step runs unchanged."""
        if loop_index <= 0:
            return
        from app.ai import prehook
        settings = self.organization_settings
        try:
            wanted = [a.key for a in prehook.ACTIONS if prehook.runs_before_step(settings, a.key)]
            if not wanted:
                return
            turns = len(self.transcript.turns)
            if turns == getattr(self, "_prestep_seen_turns", None):
                return  # no new tool result since the last check
            self._prestep_seen_turns = turns
        except Exception:
            return
        llm = await self._prehook_decision_llm()
        if llm is None:
            return
        try:
            results = self._prehook_result_candidates(current_turn=True) if prehook.ACTION_CONTEXT in wanted else []
            # After a wrong cleaning only what the user asked to have dropped is
            # still dropped. Opening such a result again is part of the ask
            # ("load each, clear it, then bring them back"), not a mistake.
            only_asked_out = self._prestep_cleaning_backfired()
            if only_asked_out:
                results = [c for c in results if c.saved]
            reads = self._read_instructions_to_check(current_turn=True) if prehook.ACTION_CONTEXT in wanted else []
            condition = prehook.guard_condition(settings) if prehook.ACTION_GUARD in wanted else ""
            instructions = self._prehook_instruction_candidates() if prehook.ACTION_INSTRUCTIONS in wanted else None
            agents = await self._prestep_agent_candidates() if prehook.ACTION_AGENTS in wanted else []
            routing = self._prestep_routing_question() if prehook.ACTION_MODEL in wanted else None
            questions = (([] if only_asked_out else prehook.step_context_questions(results))
                         + prehook.asked_out_questions(results) + prehook.read_instruction_questions(reads)
                         + prehook.agent_questions(agents))
            if condition:
                questions.append(prehook.guard_question(condition))
            if instructions:
                questions += prehook.instruction_questions(instructions[2])
            if routing:
                questions.append(routing)
            if not questions:
                return
            saved_notes = ""
            if results and getattr(self, "_notes_enabled", False) and self.report is not None:
                saved_notes = await build_notes_context(self.db, str(self.report_id))
            state = prehook.build_step_state(prompt_text, self._prestep_done(), note, reasoning, saved_notes)
            result = await llm.decide(state, questions, usage_scope=prehook.USAGE_SCOPE)
            answers = result.by_name()
            latency_ms = int(result.latency_ms or 0)
        except Exception as exc:
            logger.warning("[prehook] step decision failed: %s", exc)
            return
        if condition and await self._apply_prehook_guard(condition, answers, latency_ms, loop_index=loop_index):
            return
        if results:
            await self._apply_prehook_context(results, answers, latency_ms, loop_index=loop_index,
                                              only_asked_out=only_asked_out)
        if reads:
            await self._apply_read_instructions(reads, answers, latency_ms, loop_index)
        if agents:
            await self._apply_prestep_agents(agents, answers, latency_ms, loop_index)
        if instructions:
            await self._apply_prehook_instructions(*instructions, answers, latency_ms, loop_index=loop_index)
        if routing:
            await self._apply_prestep_routing(answers, latency_ms, loop_index)

    def _prestep_cleaning_backfired(self) -> bool:
        """True once the planner re-read something after a mid-turn cleaning:
        the cleaning took away a result it needed, so it stops for this turn."""
        if getattr(self, "_prestep_clean_off", False):
            return True
        since = getattr(self, "_prestep_cleaned_at", None)
        if since is None:
            return False
        from app.ai.context.parts import ToolCallPart
        try:
            reopened = self._reopened_call_ids()
            for turn in self.transcript.turns[since:]:
                for part in getattr(turn, "parts", None) or []:
                    # A cleared instruction read again only brings that one back.
                    if (isinstance(part, ToolCallPart) and part.tool_name != "read_instruction"
                            and str(part.id) in reopened):
                        self._prestep_clean_off = True
                        logger.info("[prehook] a cleaned result was opened again; no more cleaning this turn")
                        return True
        except Exception:
            return False
        return False

    async def _prestep_agent_candidates(self) -> list:
        """Agents a later step may ADD to the focus: the run's agents that are
        not focused yet. Only once a focus exists (before that, the opening
        decision or the planner picks), and never past the cap."""
        from app.ai import prehook
        from app.ai.context.agent_roster import load_agent_one_liners
        focus = [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
        if not focus or len(focus) >= prehook.MAX_FOCUSED_AGENTS or getattr(self.report, "agent_folder_id", None):
            return []
        pool = [d for d in self._prehook_agent_pool() if str(d.id) not in focus]
        if not pool:
            return []
        user = getattr(self.head_completion, "user", None) if self.head_completion else None
        try:
            liners = await load_agent_one_liners(self.db, pool, self.organization, user)
        except Exception:
            liners = {}
        return [
            prehook.AgentCandidate(id=str(d.id), name=str(getattr(d, "name", "") or d.id),
                                   description=liners.get(str(d.id)) or "")
            for d in pool
        ][: prehook.MAX_AGENT_CANDIDATES]

    async def _apply_prestep_agents(self, agents: list, answers: dict, latency_ms: int, loop_index: int) -> None:
        from app.ai import prehook
        focus = [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
        scored = [(c, prehook._probability(answers.get(f"agent_{i}"))) for i, c in enumerate(agents)]
        room = max(0, prehook.MAX_FOCUSED_AGENTS - len(focus))
        added = sorted(((c, p) for c, p in scored if p is not None and p >= prehook.AGENT_KEEP_AT),
                       key=lambda cp: cp[1], reverse=True)[:room]
        changed = False
        if added:
            try:
                # The loop re-renders schemas and re-scopes instructions when
                # the focus changes, as it does after set_report_agents.
                self.report.focused_data_source_ids = focus + [c.id for c, _ in added]
                self.db.add(self.report)
                await self.db.commit()
                changed = True
            except Exception:
                logger.warning("[prehook] could not add to the agent focus", exc_info=True)
                try:
                    await self.db.rollback()
                except Exception:
                    pass
        await self._record_prehook_decision(
            prehook.DECISION_AGENTS,
            "Added " + ", ".join(c.name for c, _ in added) if changed else "No further agents needed",
            {
                "changed": changed, "added": changed,
                "picked": [{"id": c.id, "name": c.name, "probability": p} for c, p in added] if changed else [],
                "options": sorted(({"value": c.name, "probability": p} for c, p in scored if p is not None),
                                  key=lambda o: o["probability"], reverse=True),
                "asked": len(scored), "threshold": prehook.AGENT_KEEP_AT,
            },
            latency_ms, loop_index=loop_index,
        )

    def _prestep_routing_question(self):
        """The model question for a later step, or None when routing is not
        this run's to decide (no router, or the user picked the model)."""
        controller = getattr(self, "_routing_controller", None)
        if controller is None or not controller.has_candidates() or self._user_picked_model():
            return None
        if getattr(self, "_custom_model_pinned", False):
            return None  # a custom decision named the model
        from app.ai.model_router import build_routing_question
        return build_routing_question(controller.candidates)

    async def _apply_prestep_routing(self, answers: dict, latency_ms: int, loop_index: int) -> None:
        from app.ai.llm.decisions import top_choice
        from app.ai.model_router import routing_decision_settings
        answer = answers.get("starting_model") or {}
        if answer.get("type") != "choice":
            return
        picked, confidence = top_choice(answer)
        controller = self._routing_controller
        target = next((m for m in controller.candidates if m.model_id == picked), None)
        if target is None:
            return
        prev_name = getattr(self.model, "name", None)
        switch = (str(target.id) != str(getattr(self.model, "id", ""))
                  and confidence >= routing_decision_settings(self.organization_settings)["min_confidence"])
        if switch:
            self._apply_routed_model(target)
        else:
            target = self.model
        probabilities = sorted(
            ({"value": str(p.get("value")), "probability": float(p.get("probability") or 0.0)}
             for p in answer.get("probabilities") or []),
            key=lambda p: -p["probability"])
        await self._record_routing_decision(
            target, prev_name, confidence, probabilities,
            getattr(self, "_prehook_model_name", None), latency_ms, loop_index=loop_index, switched=switch)

    async def _prehook_rescope_instructions(self) -> None:
        """Rebuild the standing instructions for the agents the pre-hook just
        focused. They were built at run start for the scope before the focus
        (globals only while no agent was picked), so without this a focused
        agent's own rules would be missing from the first step: the same
        re-scope a mid-run ``set_report_agents`` gets in the loop."""
        hub = self.context_hub
        builder = getattr(hub, "instruction_builder", None)
        if builder is None:
            return
        try:
            builder.data_source_ids = self._resolve_instruction_scope_ids()
            async with hub._db_lock:
                section = await builder.build(getattr(hub, "last_instruction_query", None),
                                              build_id=getattr(hub, "build_id", None))
            hub._static_cache["instructions"] = section
            hub._attach_read_instructions()
        except Exception:
            logger.warning("[prehook] instruction re-scope after the agent pick failed", exc_info=True)

    def _prehook_instruction_candidates(self):
        """(section, catalog, candidates) for the smart instructions still only
        advertised, or None when there are none."""
        from app.ai import prehook
        section = self.context_hub._static_cache.get("instructions")
        catalog = list(getattr(section, "available_instructions", None) or [])
        if not catalog:
            return None
        candidates = [
            prehook.InstructionCandidate(
                id=str(e.id), title=str(e.title or ""), description=str(e.description or ""),
                tables=list(e.table_refs or []),
            )
            for e in catalog
        ][: prehook.MAX_INSTRUCTION_CANDIDATES]
        return section, catalog, candidates

    async def _run_prehook_instructions(self, prompt_text: str) -> None:
        """Which advertised smart instructions does the request need? The ones
        the decision model is sure about are loaded in full before the first
        step, saving the planner a ``read_instruction`` step each. The rest
        stay advertised. Runs after the agent pick. Never raises."""
        from app.ai import prehook
        if getattr(self, "_prehook_pending_decision", None) is not None:
            return  # the run is stopping
        if not prehook.runs_before_turn(self.organization_settings, prehook.ACTION_INSTRUCTIONS):
            return
        llm = await self._prehook_decision_llm()
        if llm is None:
            return
        stash = getattr(self, "_prehook_stash", None) or {}
        try:
            found = self._prehook_instruction_candidates()
            if "instructions" in stash:
                # Already answered in the opening call, possibly over every
                # agent's instructions: read the answers for the ones still
                # advertised now that the agents are chosen.
                if found:
                    await self._apply_prehook_instructions(
                        *found, prehook.answers_for(found[2], stash["instructions"], "instr"),
                        int(stash.get("latency_ms") or 0))
                return
            # The opening call had no room for them: one more call, shared
            # with the saved queries (both follow the agent pick).
            saved = (await self._prehook_saved_query_candidates()
                     if "saved_query" not in stash and self._prehook_saved_query_wanted() else [])
            questions = prehook.instruction_questions(found[2] if found else []) + prehook.saved_query_questions(saved)
            if not questions:
                return
            result = await llm.decide(self._prehook_state(prompt_text), questions, usage_scope=prehook.USAGE_SCOPE)
            answers = result.by_name()
            latency_ms = int(result.latency_ms or 0)
            if saved:
                self._prehook_stash["saved_query"] = (saved, answers)
                self._prehook_stash["latency_ms"] = latency_ms
        except Exception as exc:
            logger.warning("[prehook] instructions decision failed: %s", exc)
            return
        if found:
            await self._apply_prehook_instructions(*found, answers, latency_ms)

    async def _apply_prehook_instructions(self, section, catalog, candidates, answers: dict,
                                          latency_ms: int, loop_index: int = 0) -> None:
        from app.ai import prehook
        hub = self.context_hub
        try:
            picked, scored = prehook.select_instructions(candidates, answers)
            loaded = []
            if picked:
                async with hub._db_lock:
                    loaded = await hub.instruction_builder.load_instructions_by_ids(
                        [c.id for c, _ in picked], load_mode_filter=None)
                prob = {c.id: p for c, p in picked}
                have = {str(i.id) for i in (section.items or [])}
                loaded = [i for i in loaded if str(i.id) not in have]
                for item in loaded:
                    item.load_reason = f"decision:{prob.get(str(item.id), 0):.2f}"
            if loaded:
                ids = {str(i.id) for i in loaded}
                # A copy: the built section can be a cache entry shared by
                # other runs, and this choice belongs to this request only.
                hub._static_cache["instructions"] = section.model_copy(update={
                    "items": list(section.items or []) + loaded,
                    "available_instructions": [e for e in catalog if str(e.id) not in ids],
                })
                hub._attach_read_instructions()
        except Exception as exc:
            logger.warning("[prehook] instructions decision failed: %s", exc)
            return
        titles = {c.id: c.title for c in candidates}
        names = [titles.get(str(i.id)) or (i.title or "") for i in loaded]
        options = sorted(
            ({"value": c.title, "probability": p} for c, p in scored if p is not None),
            key=lambda o: o["probability"], reverse=True)
        await self._record_prehook_decision(
            prehook.DECISION_INSTRUCTIONS,
            f"Loaded {len(loaded)} instruction{'s' if len(loaded) != 1 else ''}: {', '.join(names)}"
            if loaded else "No further instructions needed",
            {
                "changed": bool(loaded),
                "picked": [{"id": str(i.id), "name": n} for i, n in zip(loaded, names)],
                "options": options[:8],
                "asked": len(scored),
                "threshold": prehook.INSTRUCTION_KEEP_AT,
            },
            latency_ms, loop_index=loop_index,
        )

    async def _apply_prehook_agents(self, agents: list, answers: dict, latency_ms: int) -> None:
        from app.ai import prehook
        picked, scored = prehook.select_agents(agents, answers)
        changed = False
        if picked:
            try:
                # Same write set_report_agents makes: the focus is the report's,
                # so the next turn keeps it and the planner can change it.
                self.report.focused_data_source_ids = [c.id for c, _ in picked]
                self.db.add(self.report)
                await self.db.commit()
                changed = True
                await self._prehook_rescope_instructions()
            except Exception:
                logger.warning("[prehook] could not save the agent focus", exc_info=True)
                try:
                    await self.db.rollback()
                except Exception:
                    pass
        names = ", ".join(c.name for c, _ in picked)
        options = sorted(
            ({"value": c.name, "probability": p} for c, p in scored if p is not None),
            key=lambda o: o["probability"], reverse=True)
        await self._record_prehook_decision(
            prehook.DECISION_AGENTS,
            f"Focused on {names}" if changed else "Kept every agent in scope",
            {
                "changed": changed,
                "picked": [{"id": c.id, "name": c.name, "probability": p} for c, p in picked] if changed else [],
                "options": options,
                "asked": len(scored),
                "threshold": prehook.AGENT_KEEP_AT,
            },
            latency_ms,
        )

    def _shorten_result(self, cand, tier) -> int:
        """Show one result in its short form, or not at all. Returns the
        tokens saved."""
        from app.ai import prehook
        from app.ai.context.parts import estimate_tokens
        part = cand.part
        before = int(part.tokens or cand.tokens)
        part.tier = tier
        if part.digest and not part.digest.endswith(prehook.SHORT_FORM_NOTE):
            part.digest = f"{part.digest} {prehook.SHORT_FORM_NOTE}"
        part.tokens = estimate_tokens(part.model_text())
        self.__dict__.setdefault("_shortened", {})[str(part.call_id)] = len(self.transcript.turns)
        return max(0, before - int(part.tokens))

    async def _apply_prehook_context(self, results: list, answers: dict, latency_ms: int,
                                     loop_index: int = 0, only_asked_out: bool = False) -> None:
        from app.ai import prehook
        from app.ai.context.parts import Tier
        asked_out = prehook.asked_out_results(results, answers) if loop_index else set()
        if only_asked_out and not asked_out:
            return  # nothing was up for cleaning, so there is no decision to show
        items = []
        hidden = summarized = saved = 0
        for cand, prob, level in prehook.classify_results(
                results, answers, during_turn=bool(loop_index), only_asked_out=only_asked_out):
            if level == prehook.LEVEL_SUMMARY and not cand.part.digest:
                level = prehook.LEVEL_FULL  # no shorter form to show: it stays whole
            if level != prehook.LEVEL_FULL:
                saved += self._shorten_result(cand, Tier.DROPPED if level == prehook.LEVEL_HIDDEN else Tier.DIGEST)
                hidden += level == prehook.LEVEL_HIDDEN
                summarized += level == prehook.LEVEL_SUMMARY
            items.append({"tool": cand.tool_name, "title": cand.title[:160], "probability": prob, "level": level,
                          **({"user_asked": True} if cand.key in asked_out else {})})
        changed = bool(hidden or summarized)
        if loop_index and changed:
            self._prestep_cleaned_at = len(self.transcript.turns)
        if changed:
            bits = []
            if hidden:
                bits.append(f"hid {hidden}")
            if summarized:
                bits.append(f"summarized {summarized}")
            summary = (", ".join(bits) + f" of {len(items)} earlier result{'s' if len(items) != 1 else ''}").capitalize()
        else:
            summary = f"Kept all {len(items)} earlier result{'s' if len(items) != 1 else ''}"
        await self._record_prehook_decision(
            prehook.DECISION_CONTEXT, summary,
            {
                "changed": changed, "hidden": hidden, "summarized": summarized,
                "kept": len(items) - hidden - summarized, "tokens_saved": saved, "items": items,
                "threshold": prehook.STEP_CONTEXT_KEEP_AT if loop_index else prehook.CONTEXT_KEEP_AT,
                "hide_below": 0.0 if loop_index else prehook.CONTEXT_HIDE_AT,
            },
            latency_ms, loop_index=loop_index,
        )

    async def _prehook_saved_query_candidates(self, every_agent: bool = False) -> list:
        """Saved queries (catalog entities) of the agents in play that take no
        parameters. The entity builder applies the catalog and access rules.
        ``every_agent``: of every agent the pick may choose, while it is open."""
        from app.ai import prehook
        focus = [] if every_agent else [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
        ids = focus or [str(d.id) for d in self._prehook_agent_pool()]
        if not ids:
            return []
        async with self.context_hub._db_lock:
            rows = await self.context_hub.entity_builder.load_entities(
                keywords=[], top_k=prehook.MAX_SAVED_QUERIES * 2,
                require_source_assoc=True, data_source_ids=ids,
            )
        out = []
        for e in rows:
            if list(getattr(e, "parameters", None) or []):
                continue  # parameter values need their own decision: not yet
            columns = []
            data = getattr(e, "data", None)
            for col in (data.get("columns") if isinstance(data, dict) else None) or []:
                name = (col.get("field") or col.get("headerName") or col.get("name")) if isinstance(col, dict) else col
                if name:
                    columns.append(str(name))
            out.append(prehook.SavedQueryCandidate(
                id=str(e.id), title=str(getattr(e, "title", "") or ""),
                description=str(getattr(e, "description", "") or ""),
                agent_names=[str(d.name) for d in (getattr(e, "data_sources", None) or [])],
                columns=columns,
                agent_ids=[str(d.id) for d in (getattr(e, "data_sources", None) or [])],
            ))
        return out[: prehook.MAX_SAVED_QUERIES]

    async def _run_prehook_saved_query(self, prompt_text: str) -> None:
        """Does a saved query already answer the request? A confident pick,
        clearly ahead of the next best, becomes the run's first tool call
        (``describe_entity`` in create mode), issued through the normal planner
        path by ``_iter_planner_events_with_span``. Never raises."""
        from app.ai import prehook
        if getattr(self, "_prehook_pending_decision", None) is not None:
            return  # the run is stopping (continue-or-stop said so)
        if not self._prehook_saved_query_wanted():
            return
        llm = await self._prehook_decision_llm()
        if llm is None:
            return
        stash = getattr(self, "_prehook_stash", None) or {}
        try:
            if "saved_query" in stash:
                candidates, answers = stash["saved_query"]
                latency_ms = int(stash.get("latency_ms") or 0)
            else:
                candidates = await self._prehook_saved_query_candidates()
                if not candidates:
                    return
                result = await llm.decide(self._prehook_state(prompt_text),
                                          prehook.saved_query_questions(candidates),
                                          usage_scope=prehook.USAGE_SCOPE)
                answers, latency_ms = result.by_name(), int(result.latency_ms or 0)
            if not candidates:
                return
            # Asked while the agent pick was open: only the picked agents' count.
            focus = [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
            pick, prob, probabilities = prehook.pick_saved_query(candidates, answers, agent_ids=focus or None)
        except Exception as exc:
            logger.warning("[prehook] saved-query decision failed: %s", exc)
            return
        run = pick is not None
        if run:
            from app.schemas.ai.planner import Action, PlannerDecision
            action = Action(
                type="tool_call", name="describe_entity",
                arguments={"name_or_id": pick.id, "should_create": True},
                id=f"toolu_prehook{_uuid_mod.uuid4().hex[:24]}",
                trigger=prehook.TRIGGER_PREHOOK,
            )
            self._prehook_pending_decision = PlannerDecision(
                analysis_complete=False, plan_type="action",
                action=action, actions=[action], streaming_complete=True,
            )
        await self._record_prehook_decision(
            prehook.DECISION_SAVED_QUERY,
            f"Matched saved query: {pick.title}" if run else "No saved query matched",
            {
                "changed": run,
                "picked": ({"id": pick.id, "name": pick.title, "probability": prob} if pick is not None else None),
                "options": probabilities[:6],
                "asked": len(candidates),
                "threshold": prehook.SAVED_QUERY_ACT_AT,
                "margin": prehook.SAVED_QUERY_MARGIN,
            },
            latency_ms,
        )

    # ── custom decisions (app/ai/custom_decisions.py) ────────────────────

    async def _custom_decisions(self) -> list:
        """This run's custom decisions: the organization's, as its harness
        changed them, plus the harness's own. Loaded once per run."""
        if getattr(self, "_custom_decisions_loaded", None) is None:
            from app.services.harness_decision_service import harness_decision_service
            harness_id = getattr(self.organization_settings, "harness_id", None)
            self._custom_decisions_loaded = await harness_decision_service.for_run(
                self.db, self.organization, harness_id)
        return self._custom_decisions_loaded

    def _latest_result_text(self) -> str:
        """What the previous step returned, as the planner reads it."""
        from app.ai.context.parts import ToolResultPart
        try:
            for turn in reversed(self.transcript.turns):
                parts = [p for p in (getattr(turn, "parts", None) or []) if isinstance(p, ToolResultPart)]
                if parts:
                    return "\n\n".join(f"{p.tool_name}:\n{p.content}" for p in parts if p.content)
        except Exception:
            return ""
        return ""

    def _instructions_in_play(self) -> list:
        """The always-on instructions and the ones loaded or read so far."""
        try:
            section = self.context_hub.get_view().static.instructions
            cleared = set(getattr(section, "cleared_ids", None) or [])
            return [i for i in list(getattr(section, "items", None) or []) + list(getattr(section, "read_items", None) or [])
                    if str(getattr(i, "id", "")) not in cleared]
        except Exception:
            return []

    async def _custom_llm(self, model_id: str):
        """``(llm, is_decision_model, name)`` for one answering model, or None
        when it cannot be used: gone, disabled, or not open to this user.
        ``""`` is the run's own chat model. Loaded once per run."""
        cache = self.__dict__.setdefault("_custom_llms", {})
        if model_id in cache:
            return cache[model_id]
        entry = None
        try:
            from app.ai.llm import LLM
            from app.ai.model_router import user_may_use_model
            from app.dependencies import async_session_maker
            from app.models.llm_model import LLMModel
            from app.models.llm_provider import LLMProvider
            model = self.model
            if model_id:
                model = (await self.db.execute(
                    select(LLMModel).join(LLMModel.provider)
                    .filter(LLMModel.id == str(model_id), LLMModel.organization_id == self.organization.id)
                    .filter(LLMModel.deleted_at == None, LLMModel.is_enabled == True)  # noqa: E711,E712
                    .filter(LLMProvider.deleted_at == None, LLMProvider.is_enabled == True)  # noqa: E711,E712
                )).unique().scalar_one_or_none()
            user = getattr(self.head_completion, "user", None) if self.head_completion else None
            # The answering model reads the user's request: same access rule
            # as any model they chat with.
            if model is not None and await user_may_use_model(self.db, self.organization, user, model):
                entry = (
                    LLM(model, usage_session_maker=async_session_maker, usage_context=self.usage_limit_context),
                    getattr(model, "model_kind", None) == "decision",
                    getattr(model, "name", None) or getattr(model, "model_id", None) or "",
                )
        except Exception:
            logger.warning("[custom decisions] could not load model %s", model_id, exc_info=True)
        cache[model_id] = entry
        return entry

    async def _start_custom_decisions(self, loop_index: int, prompt_text: str, note: str = ""):
        """Start asking this hook's custom decisions and return the pending
        ask (or None). It runs while the built-in decisions are asked, so it
        adds no wait of its own; only models are called here, the run's
        database session is left alone. Never raises.

        Custom decisions are someone's explicit rules, so they do not depend
        on the built-in decisions' switch. Each is answered by the model it
        names, else the run's decision model (the harness's, else the
        organization's), else the run's own chat model: a rule still works
        where no decision model is connected."""
        try:
            if self._is_sub_agent or (self.mode or "chat") != "chat":
                return None
            if self.report is None or self.organization is None or self.db is None:
                return None
            from app.ai import custom_decisions as custom, prehook
            from app.ai.model_router import default_decision_model_id
            wanted = custom.for_hook(await self._custom_decisions(), loop_index)
            targets: dict = {}
            if any(d.action == custom.ACTION_CLEAN_CONTEXT for d in wanted):
                targets = custom.clean_targets(wanted, self._custom_clean_candidates(loop_index))
                wanted = [d for d in wanted if d.action != custom.ACTION_CLEAN_CONTEXT or d.id in targets]
            if not wanted:
                return None
            if loop_index > 0:
                turns = len(self.transcript.turns)
                if turns == getattr(self, "_custom_seen_turns", None):
                    return None  # no new result since the last check
                self._custom_seen_turns = turns
                base = prehook.build_step_state(prompt_text, self._prestep_done(), note)
            else:
                base = self._prehook_state(prompt_text)
            result = self._latest_result_text() if loop_index > 0 else ""
            instructions = custom.render_instructions(self._instructions_in_play())
            grouped = custom.groups(wanted, loop_index, default_decision_model_id(self.organization_settings) or "")
            # Models are loaded here, on the run's session, before the ask
            # leaves it. A model that cannot be used falls back to the run's.
            answerers = {}
            for key in grouped:
                named = await self._custom_llm(key[0]) if key[0] else None
                entry = named or await self._custom_llm("")
                if entry is None:
                    continue
                llm, is_decision, name = entry
                fallback = None
                if named is None:
                    fallback = custom.FALLBACK_UNAVAILABLE if key[0] else custom.FALLBACK_NO_DECISION_MODEL
                answerers[key] = (llm, custom.Answerer(name, "decision" if is_decision else "chat", fallback))

            async def ask():
                answers: dict = {}
                answered_by: dict = {}
                latency = 0

                async def one(key, members):
                    llm, answerer = answerers[key]
                    state = custom.build_state(
                        base, result=result if key[1] else "", instructions=instructions if key[2] else "")
                    questions = [custom.question(i, d) for i, d in members]
                    for i, d in members:
                        questions += custom.clean_questions(i, d, targets.get(d.id, []))
                    if answerer.kind == "decision":
                        res = await llm.decide(state, questions, usage_scope=prehook.USAGE_SCOPE)
                        return res.by_name(), int(res.latency_ms or 0)
                    started = _time.monotonic()
                    text = await llm.ainference(custom.chat_prompt(state, questions), system=custom.CHAT_SYSTEM,
                                                usage_scope=prehook.USAGE_SCOPE)
                    return (custom.parse_chat_answers(text, questions),
                            int((_time.monotonic() - started) * 1000))

                keys = [k for k in grouped if answerers.get(k)]
                done = await asyncio.gather(*(one(k, grouped[k]) for k in keys), return_exceptions=True)
                for key, res in zip(keys, done):
                    if isinstance(res, Exception):
                        logger.warning("[custom decisions] a decision call failed: %s", res)
                        continue
                    got, ms = res
                    answers.update(got)
                    latency = max(latency, ms)
                    answered_by.update({d.id: answerers[key][1] for _, d in grouped[key]})
                return wanted, answers, latency, answered_by, targets

            return asyncio.create_task(ask())
        except Exception:
            logger.warning("[custom decisions] could not start", exc_info=True)
            return None

    async def _custom_use_model(self, outcome) -> dict:
        """Run on the model a decision names. The user's own pick, and their
        access to the model, both win over the rule."""
        from app.ai.model_router import user_may_use_model
        from app.models.llm_model import LLMModel
        from app.models.llm_provider import LLMProvider
        if self._user_picked_model():
            return {"applied": False, "reason": "the user chose the model"}
        model = (await self.db.execute(
            select(LLMModel).join(LLMModel.provider)
            .filter(LLMModel.id == outcome.decision.target_id, LLMModel.organization_id == self.organization.id)
            .filter(LLMModel.deleted_at == None, LLMModel.is_enabled == True)  # noqa: E711,E712
            .filter(LLMModel.model_kind != "decision")
            .filter(LLMProvider.deleted_at == None, LLMProvider.is_enabled == True)  # noqa: E711,E712
        )).unique().scalar_one_or_none()
        if model is None:
            return {"applied": False, "reason": "the model is not available"}
        name = getattr(model, "name", None) or getattr(model, "model_id", None)
        user = getattr(self.head_completion, "user", None) if self.head_completion else None
        if not await user_may_use_model(self.db, self.organization, user, model):
            return {"applied": False, "target": name, "reason": "this user may not use the model"}
        # A rule someone wrote decides the model: the built-in router stays out.
        self._custom_model_pinned = True
        if str(model.id) != str(getattr(self.model, "id", "")):
            self._apply_effective_model(model, cause="routing")
        return {"applied": True, "target": name}

    async def _custom_add_agent(self, outcome, loop_index: int) -> dict:
        """Put the agent a decision names in focus, if this run may use it."""
        target = outcome.decision.target_id
        pool = {str(d.id): d for d in self._prehook_agent_pool()}
        if target not in pool:
            return {"applied": False, "reason": "the agent is not available in this conversation"}
        name = str(getattr(pool[target], "name", "") or target)
        focus = [str(x) for x in (getattr(self.report, "focused_data_source_ids", None) or [])]
        if target in focus:
            return {"applied": False, "target": name, "reason": "already in focus"}
        self.report.focused_data_source_ids = focus + [target]
        self.db.add(self.report)
        await self.db.commit()
        if loop_index == 0:
            await self._prehook_rescope_instructions()
        return {"applied": True, "target": name}

    def _custom_start_fresh(self) -> dict:
        """Take every earlier turn's results out of the context, whatever
        their size (the built-in cleaning only weighs the large ones)."""
        from app.ai.context.parts import Tier, ToolResultPart
        dropped = 0
        k = int(getattr(self.transcript, "history_turn_count", 0) or 0)
        for turn in self.transcript.turns[:k]:
            for part in getattr(turn, "parts", None) or []:
                if isinstance(part, ToolResultPart) and part.tier is not Tier.DROPPED:
                    part.tier = Tier.DROPPED
                    dropped += 1
        return {"applied": bool(dropped), "dropped": dropped,
                **({} if dropped else {"reason": "there were no earlier results"})}

    def _custom_clean_candidates(self, loop_index: int) -> list:
        """What a "clean context" rule may take out: before a turn, the earlier
        turns' results; before a step, this turn's that the agent has read."""
        from app.ai import prehook
        from app.ai.context.parts import estimate_tokens
        out = [c for c in self._prehook_result_candidates(current_turn=loop_index > 0) if c.part.digest]
        for read in self._read_instructions_to_check(current_turn=loop_index > 0, asked_before=True):
            if read.parts:
                out.append(prehook.ResultCandidate(
                    key=read.id, tool_name="read_instruction", title=f"{read.title}. {read.text[:240]}",
                    tokens=sum(int(p.tokens or estimate_tokens(p.content or "")) for p in read.parts),
                    part=read, kind=prehook.KIND_INSTRUCTIONS, why=read.why))
        return out

    def _custom_clean(self, picked: list) -> tuple:
        """Shorten these results: ``(rows for the record, tokens saved)``. One
        that another decision cleaned in the meantime is left out."""
        from app.ai import prehook
        from app.ai.context.parts import Tier
        items, saved = [], 0
        for cand, prob in picked:
            if cand.kind == prehook.KIND_INSTRUCTIONS:
                open_parts = [p for p in cand.part.parts if p.tier is Tier.FULL]
                if not open_parts:
                    continue
                self.context_hub.set_instructions_cleared([cand.part.id])
                saved += sum(self._shorten_instruction(cand.part, p) for p in open_parts)
            else:
                if cand.part.tier is not Tier.FULL or not cand.part.digest:
                    continue
                saved += self._shorten_result(cand, Tier.DIGEST)
            items.append({"tool": cand.tool_name, "title": cand.title[:160], "probability": prob,
                          "level": prehook.LEVEL_SUMMARY, "by_rule": True})
        return items, saved

    @staticmethod
    def _custom_kept(targets: dict) -> list:
        """Rows for the results the rules were asked about and left whole."""
        from app.ai import prehook
        from app.ai.context.parts import Tier
        rows = {}
        for cand in (c for asked in targets.values() for c in asked):
            parts = cand.part.parts if cand.kind == prehook.KIND_INSTRUCTIONS else [cand.part]
            if any(p.tier is Tier.FULL for p in parts):
                rows[cand.key] = {"tool": cand.tool_name, "title": cand.title[:160], "level": prehook.LEVEL_FULL}
        return list(rows.values())

    async def _finish_custom_decisions(self, pending, loop_index: int) -> None:
        """Apply the answers: a blocking yes ends the run with its message; a
        "tell the agent" yes becomes a note in the planner's context; a model,
        agent or fresh-start yes does that; and the hook's checks are recorded
        as one decision step. Never raises."""
        if pending is None:
            return
        try:
            wanted, answers, latency_ms, answered_by, targets = await pending
            from app.ai import custom_decisions as custom, prehook
            results = custom.outcomes(wanted, answers)
            if not hasattr(self, "_decision_notes"):
                self._decision_notes = {}
            blocked = custom.blocking(results)
            effects: dict = {}
            clean_items, clean_saved = [], 0
            if blocked is not None:
                from app.schemas.ai.planner import PlannerDecision
                # A block wins over anything the built-in decisions queued.
                self._prehook_pending_decision = PlannerDecision(
                    analysis_complete=True, final_answer=custom.block_message(blocked), streaming_complete=True)
            else:
                custom.update_notes(self._decision_notes, results)
                for kind, picked, apply in (
                    ("model", [custom.model_switch(results)], self._custom_use_model),
                    ("agent", custom.agents_to_add(results), lambda o: self._custom_add_agent(o, loop_index)),
                ):
                    for outcome in [o for o in picked if o is not None]:
                        try:
                            effects[outcome.decision.id] = await apply(outcome)
                        except Exception:
                            logger.warning("[custom decisions] could not apply the %s action", kind, exc_info=True)
                            try:
                                await self.db.rollback()
                            except Exception:
                                pass
                            effects[outcome.decision.id] = {"applied": False, "reason": "it could not be applied"}
                fresh = custom.starts_fresh(results)
                if fresh is not None:
                    effects[fresh.decision.id] = self._custom_start_fresh()
                for index, decision in enumerate(wanted):
                    if decision.id not in targets:
                        continue
                    done, saved = self._custom_clean(custom.cleaned(index, decision, targets[decision.id], answers))
                    clean_items += done
                    clean_saved += saved
                    effects[decision.id] = {
                        "applied": bool(done), "cleaned": len(done), "tokens_saved": saved,
                        **({} if done else {"reason": "it held for none of the results still shown in full"})}
            await self._record_prehook_decision(
                custom.DECISION_CUSTOM, custom.summary(results),
                custom.to_json(results, blocked, effects, answered_by), latency_ms, loop_index=loop_index)
            if clean_items:
                # The same row as the built-in cleaning, what was kept
                # included. It does not name the rule: that is the trace's.
                n = len(clean_items)
                kept = self._custom_kept(targets)
                await self._record_prehook_decision(
                    prehook.DECISION_CONTEXT, f"Summarized {n} of {n + len(kept)} earlier result{'s' if n + len(kept) != 1 else ''}",
                    {"changed": True, "hidden": 0, "summarized": n, "kept": len(kept), "tokens_saved": clean_saved,
                     "items": clean_items + kept, "decision_model": ", ".join(dict.fromkeys(
                         answered_by[i].name for i in targets if i in answered_by)) or None},
                    0, loop_index=loop_index)
        except Exception:
            logger.warning("[custom decisions] could not apply", exc_info=True)

    def _render_decision_checks(self) -> str | None:
        from app.ai import custom_decisions as custom
        return custom.render_notes(getattr(self, "_decision_notes", None) or {})

    async def _record_prehook_decision(self, action: str, summary: str, result_json: dict,
                                       latency_ms: int = 0, loop_index: int = 0) -> None:
        """Record one pre-hook decision as a tool execution (kind="decision",
        trigger="prehook") with its own block, and stream it to the UI: the same
        steps the model-routing decision takes. A decision that changed nothing
        is recorded too, so the trace can answer "why didn't it match?"."""
        from app.ai import prehook
        titles = {
            prehook.DECISION_AGENTS: "Agents",
            prehook.DECISION_CONTEXT: "Earlier results",
            prehook.DECISION_SAVED_QUERY: "Saved query",
            prehook.DECISION_INSTRUCTIONS: "Instructions",
            prehook.DECISION_CLEAR_INSTRUCTIONS: "Instructions in use",
            prehook.DECISION_GUARD: "Continue or stop",
            "custom": "Custom decisions",
        }
        try:
            payload = dict(result_json or {})
            payload["decision"] = action
            # Custom decisions name their own answering models; the built-in ones
            # are always asked of the run's decision model.
            payload.setdefault("decision_model", getattr(self, "_prehook_model_name", None))
            payload["latency_ms"] = int(latency_ms or 0)
            payload["hook"] = "step" if loop_index else "turn"
            te = await self.project_manager.start_tool_execution(
                self.db,
                agent_execution=self.current_execution,
                plan_decision_id=None,
                tool_name=prehook.TOOL_NAME,
                tool_action=action,
                arguments_json={},
                persist_before_dispatch=False,
                kind=prehook.KIND_DECISION,
                trigger=prehook.TRIGGER_PRESTEP if loop_index else prehook.TRIGGER_PREHOOK,
            )
            # Recorded after the fact: back-date the start by the decision
            # call's own latency so the step's duration is the time it took.
            if latency_ms and getattr(te, "started_at", None) is not None:
                from datetime import timedelta as _timedelta
                te.started_at = te.started_at - _timedelta(milliseconds=int(latency_ms))
            te = await self.project_manager.finish_tool_execution(
                self.db, tool_execution=te, status="success", success=True,
                result_summary=summary, result_json=payload,
            )
            block = await self.project_manager.insert_standalone_tool_block(
                self.db,
                completion=self.system_completion,
                agent_execution=self.current_execution,
                tool_execution=te,
                loop_index=loop_index,
                title=titles.get(action, "Decision"),
                icon="⚡",
            )
            block_schema = await serialize_block_v2(self.db, block)
            seq = await self.project_manager.next_seq(self.db, self.current_execution)
            await self._emit_sse_event(SSEEvent(
                event="block.upsert",
                completion_id=str(self.system_completion_id),
                agent_execution_id=str(self.current_execution.id),
                seq=seq,
                data={"block": block_schema.model_dump()},
            ))
            logger.info("[prehook] %s: %s (%d ms)", action, summary, int(latency_ms or 0))
        except Exception as exc:
            logger.warning(f"[prehook] could not record the {action} decision: {exc!r}")

    async def _setup_delegate_models(self) -> None:
        """Give the delegate tool this user's models as its `model` choices.

        The planner otherwise has to guess a model id — and admin-owned ids
        (Bedrock ARNs, Azure deployments, Vertex ids) are not guessable, so a
        named model was refused as "no access". The list is the same one the
        server resolves against (delegate_model_options), so every option is
        accepted; the server still re-checks access on the call. With
        overrides disabled, or no usable model, `model` is dropped.
        """
        catalog = self.planner.tool_catalog or []
        tool = next((t for t in catalog if t.name == "delegate"), None)
        if tool is None or not self.db or not self.organization:
            return
        from app.services.sub_agent_service import (
            build_delegate_schema, delegate_model_options, sub_agent_limits,
        )
        options = []
        try:
            if sub_agent_limits(self.organization_settings)["allow_model_override"]:
                user = None
                if self._asker_user_id:
                    from app.models.user import User
                    user = await self.db.get(User, self._asker_user_id)
                # An asker we can't load must not get an ungated list.
                if user is not None or not self._asker_user_id:
                    options = await delegate_model_options(self.db, self.organization, user)
        except Exception:
            logger.warning("[delegate] model options failed; offering none", exc_info=True)
            options = []
        current_id = str(getattr(self.model, "id", "") or "") or None
        tool.schema = build_delegate_schema(tool.schema, options, current_model_id=current_id)

    def _apply_routed_model(self, model) -> None:
        """Auto-router escalation entry point (kept for RoutingController)."""
        self._apply_effective_model(model, cause="routing")

    def _planner_capability_model_id(self) -> Optional[str]:
        """Capability id of the model serving the planner now (selects the
        per-family model notes in its system prompt)."""
        from app.ai.llm.reasoning import capability_model_id
        model = self.model
        if model is None:
            return None
        return capability_model_id(getattr(model, "model_id", None), getattr(model, "config", None))

    def _routing_prompt_state(self) -> tuple:
        """(current_model_label, routing_state) for the planner's runtime head.

        routing_state: None when the Auto router is inactive for this run;
        "small" while still on the starting small model (escalation available);
        "routed" after a mid-run switch (route-back-down available). The label
        is the human model name so the planner can recognize itself without
        provider-id decoding.
        """
        label = getattr(self.model, "name", None) or getattr(self.model, "model_id", None)
        if self._routing_controller is None:
            return label, None
        if self._routing_escalated:
            return label, "routed"
        return label, "small"

    def _apply_effective_model(self, model, cause: str = "routing") -> None:
        """Swap the model used by the planner and all subsequent tool calls.

        Shared by the Auto model router (``cause='routing'``, planner-chosen
        quality escalation) and LLM fallback (``cause='fallback'``,
        harness-chosen availability substitution). Rebuilds the planner's LLM so
        the next planner turn uses the new model, and updates self.model so
        every runtime_ctx built after this (create_data codegen, artifacts, …)
        propagates the choice. One-way and sticky.
        """
        from app.ai.llm import LLM
        self.model = model
        self._thinking_config = _effort_to_thinking_config(
            getattr(self, "_reasoning_effort", None), getattr(model, "model_id", None)
        )
        if cause == "routing":
            self._routing_escalated = True
        else:
            self._fallback_engaged = True
        # Persist the escalated model onto the system completion so the answer's
        # model badge (reports view) and any audit/eval reflect the model that
        # actually ran, not the small model the run started on. Escalation is
        # one-way and sticky, so this is the final effective model; the pending
        # change is flushed by the run's status finalize (success/stopped/error).
        try:
            if getattr(self, "system_completion", None) is not None:
                effective_model_id = getattr(model, "model_id", None)
                if effective_model_id:
                    self.system_completion.model = effective_model_id
                    self.db.add(self.system_completion)
        except Exception:
            logger.warning("[routing] failed to stamp effective model on completion", exc_info=True)
        try:
            self.planner.llm = LLM(
                model,
                usage_session_maker=async_session_maker,
                usage_context=self.usage_limit_context,
            )
        except Exception:
            logger.warning("[routing] failed to rebuild planner LLM on escalation", exc_info=True)

    async def _setup_llm_fallback(self) -> None:
        """Bind a FallbackController for this run (Enterprise).

        Active only when the instance is licensed for ``llm_fallback``, the
        org's toggle is on, and the configured order resolves to at least one
        live model. Otherwise fallback is inert and LLM errors surface exactly
        as they did before this feature existed.
        """
        self._fallback_controller = None
        try:
            from app.ee.license import has_feature
            if not has_feature("llm_fallback"):
                return
            cfg = self.organization_settings.get_config("llm_fallback") if self.organization_settings else None
            if not bool(getattr(cfg, "value", False)):
                return
            if not (self.db and self.organization and self.model is not None):
                return
            from app.ai.llm.fallback import (
                FallbackController,
                get_fallback_order,
                resolve_fallback_chain,
            )
            order = get_fallback_order(self.organization_settings)
            # Access control: the chain is filtered to models THIS run's user may
            # use (EE llm_access_control) — same principle as routing candidates.
            _fb_user = getattr(self.head_completion, "user", None)
            chain = await resolve_fallback_chain(self.db, self.organization, order, user=_fb_user)
            if chain:
                self._fallback_controller = FallbackController(chain, current_model=self.model)
                logger.info(
                    "[fallback] active: %d candidate(s), effective model=%s",
                    len(chain), getattr(self.model, "name", None),
                )
        except Exception:
            logger.warning("[fallback] setup failed; fallback inert for this run", exc_info=True)

    async def _persist_fallback_switch(self, fb_model, err_payload: dict, loop_index: int) -> None:
        """Apply a fallback model swap and disclose it in the transcript.

        Shared by the planner ``stream_error`` path and the loop-level rescue
        in ``main_execution``. Persists the switch as a ``route_model`` tool
        execution + standalone block, so it renders inline in the transcript
        (same component as router escalations) and survives reloads — in a
        mixed-model completion these blocks are the boundary markers of who
        served what. Then emits the informational ``llm.fallback`` SSE. All
        persistence is best-effort: a failed disclosure write must never undo
        the swap itself.
        """
        _prev_name = getattr(self.model, "name", None) if self.model else None
        self._apply_effective_model(fb_model, cause="fallback")
        logger.info(
            "[fallback] %s -> %s (code=%s)",
            _prev_name, fb_model.name, err_payload.get("code"),
        )
        try:
            _fb_te = await self.project_manager.start_tool_execution(
                self.db,
                agent_execution=self.current_execution,
                plan_decision_id=None,
                tool_name="route_model",
                tool_action="fallback",
                arguments_json={"cause": "fallback", "code": err_payload.get("code")},
                # The model switch already happened; this is a retrospective
                # audit marker, so keep its historical single-commit path.
                persist_before_dispatch=False,
            )
            _fb_te = await self.project_manager.finish_tool_execution(
                self.db,
                tool_execution=_fb_te,
                status="success",
                success=True,
                result_summary=f"Fell back to {fb_model.name} — {_prev_name} unavailable",
                result_json={
                    "routed": True,
                    "cause": "fallback",
                    "model": fb_model.model_id,
                    "model_name": fb_model.name,
                    "provider_type": getattr(getattr(fb_model, "provider", None), "provider_type", None),
                    "from_model": _prev_name,
                    "code": err_payload.get("code"),
                    "provider_message": err_payload.get("provider_message"),
                },
            )
            _fb_block = await self.project_manager.insert_standalone_tool_block(
                self.db,
                completion=self.system_completion,
                agent_execution=self.current_execution,
                tool_execution=_fb_te,
                loop_index=loop_index,
                title="Model fallback",
                icon="🔁",
            )
            _fb_schema = await serialize_block_v2(self.db, _fb_block)
            _fb_seq = await self.project_manager.next_seq(self.db, self.current_execution)
            await self._emit_sse_event(SSEEvent(
                event="block.upsert",
                completion_id=str(self.system_completion_id),
                agent_execution_id=str(self.current_execution.id),
                seq=_fb_seq,
                data={"block": _fb_schema.model_dump()},
            ))
        except Exception as _fb_blk_exc:
            logger.warning(f"[fallback] switch block persist failed: {_fb_blk_exc!r}")
        try:
            seq = await self.project_manager.next_seq(self.db, self.current_execution)
            await self._emit_sse_event(SSEEvent(
                event="llm.fallback",
                completion_id=str(self.system_completion_id),
                agent_execution_id=str(self.current_execution.id),
                seq=seq,
                data={
                    "from_model": _prev_name,
                    "from_provider": err_payload.get("provider"),
                    "to_model": fb_model.name,
                    "to_model_id": fb_model.model_id,
                    "to_provider": getattr(getattr(fb_model, "provider", None), "provider_type", None),
                    "code": err_payload.get("code"),
                    "provider_message": err_payload.get("provider_message"),
                },
            ))
        except Exception:
            pass

    async def _apply_email_availability_filter(self) -> None:
        """Hide ``send_email`` from the planner catalog when no outbound email
        transport resolves for this org.

        The tool is registered as always-active (so it stays executable), but it
        must only be advertised to the planner when email can actually be sent.
        Availability mirrors the send path's resolver (AI mailbox → org SMTP →
        global), so a tool configured via the UI (org SMTP) counts even when the
        global bow-config SMTP is empty.
        """
        catalog = self.planner.tool_catalog or []
        if not any(t.name == "send_email" for t in catalog):
            return

        available = False
        if self.db and self.organization:
            try:
                from app.services.email_client_resolver import is_outbound_available
                available = await is_outbound_available(
                    self.db, str(self.organization.id), purpose="analyst"
                )
            except Exception:
                logger.warning("[agent] email availability check failed", exc_info=True)
                available = False

        if not available:
            self.planner.tool_catalog = [t for t in catalog if t.name != "send_email"]

    def _schedule_bg_write(self, label: str, coro):
        """Schedule a background DB write coroutine.

        The coroutine is wrapped so failures are logged with
        `[agent.bg_write]` rather than escaping (which would crash the
        event loop). The task is tracked in ``self._pending_writes`` so
        ``_drain_bg_writes`` can wait on it before
        ``completion.finished`` is emitted.
        """
        async def _runner():
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._bg_write_failures += 1
                logger.error(
                    "[agent.bg_write] %s failed: %r (failures so far: %d)",
                    label, exc, self._bg_write_failures,
                    exc_info=True,
                )
        task = asyncio.create_task(_runner(), name=f"agent.bg_write.{label}")
        self._pending_writes.append(task)
        return task

    # ---- create_data background visualization inference ------------------

    # ------------------------------------------------------------------
    # Background tool runs (docs/design/background-tool-execution.md)
    # ------------------------------------------------------------------

    def _background_allowed_for_run(self) -> bool:
        """Whether a backgroundable call of THIS run may detach.

        Off with the org setting (or BOW_BACKGROUND_TOOLS=0), and always for
        eval runs and sub-agents: their callers read the tool's result inline.
        """
        if getattr(self, "is_eval_run", False) or getattr(self, "_is_sub_agent", False):
            return False
        from app.ai.runner.background import background_enabled
        return background_enabled(self.organization_settings)

    def _background_wait_for(self, tool, tool_input: dict) -> Optional[int]:
        """Take ``wait_s`` out of a backgroundable call's arguments and return
        how long to wait inline, or None when this call runs as before."""
        spec = getattr(tool, "spec", None)
        if not getattr(spec, "backgroundable", False):
            return None
        from app.ai.runner.background import effective_wait_s, pop_wait_s
        requested = pop_wait_s(tool_input)
        if not self._background_allowed_for_run():
            return None
        return effective_wait_s(requested, spec)

    async def _run_backgroundable(
        self, tool, tool_name: str, tool_input: dict, runtime_ctx: dict, emit,
        tool_execution, inv, wait_s: int,
    ) -> dict:
        """Run a backgroundable call: attached for up to ``wait_s``, then
        detached (§4.2). Returns the tool's result, or the synthetic
        ``running_in_background`` result (``detached: True``)."""
        from app.ai.runner import background as bg

        te_id = str(tool_execution.id) if tool_execution is not None else None
        if te_id is None:
            return await self.tool_runner.run(tool, tool_input, runtime_ctx, emit)

        spec = tool.spec
        await bg.write_row(self._session_maker, te_id, backgroundable=True)
        tool_execution.backgroundable = True

        per_report_cap, per_org_cap = bg.background_caps(self.organization_settings)
        try:
            n_report, n_org = await bg.count_background(
                self._session_maker,
                report_id=str(self.report_id) if self.report else None,
                organization_id=str(self.organization.id) if self.organization else None,
            )
        except Exception:
            n_report, n_org = 0, 0
        if n_report >= per_report_cap or n_org >= per_org_cap:
            # At the cap the call stays attached under today's limits.
            logger.info("[agent] background cap reached (%s/%s report, %s/%s org); %s runs attached",
                        n_report, per_report_cap, n_org, per_org_cap, tool_name)
            result = await self.tool_runner.run(tool, tool_input, runtime_ctx, emit)
            obs = result.get("observation") if isinstance(result, dict) and "observation" in result else result
            if isinstance(obs, dict) and _observation_failed(obs):
                obs["background_unavailable"] = "The background-run limit was reached, so this ran attached."
            return result

        job = bg.BackgroundJob(
            tool_execution_id=te_id,
            tool_name=tool_name,
            report_id=str(self.report_id) if self.report else None,
            organization_id=str(self.organization.id) if self.organization else None,
        )
        # The tool's stop signal is the job's own: the turn's Stop reaches it
        # only while attached (bridged in run_attached), the job's Stop after.
        runtime_ctx["sigkill_event"] = job.kill_event
        runtime_ctx["_background_hard_timeout_s"] = int(getattr(spec, "max_background_s", 1800) or 1800)
        if getattr(spec, "detach_after_setup", False):
            job.detach_safe.clear()
            runtime_ctx["_background_ready"] = job.detach_safe

        async def bg_emit(ev):
            job.note_event(ev)
            if not job.detached:
                await emit(ev)
                return
            # Detached: the same persistence as inline (query/step/viz rows),
            # no SSE — the turn may be over; the card polls the row. While the
            # turn still runs, those writes would share its session: defer.
            job.deferred_events.append(ev)
            if not self._detached_writes_must_wait():
                await self._flush_deferred_events(job, tool_name, tool_input, inv)
            if job.progress_write_due():
                values = {"heartbeat_at": bg.utcnow()}
                if job.last_progress:
                    values["progress_json"] = job.last_progress
                await bg.write_row(self._session_maker, te_id, **values)

        async def on_detach(_job, reason):
            # From here the tool must not touch the agent's session, and no
            # one is waiting for its chart inference or its reasoning stream.
            runtime_ctx["_tool_detached"] = True
            runtime_ctx["db"] = None
            runtime_ctx["defer_viz_inference"] = False
            runtime_ctx["reasoning_callback"] = None
            now = bg.utcnow()
            await bg.write_row(
                self._session_maker, te_id,
                status="background", background_at=now, background_reason=reason,
                wake_on_finish=True, heartbeat_at=now, backgroundable=True,
                **({"progress_json": _job.last_progress} if _job.last_progress else {}),
            )
            tool_execution.status = "background"
            tool_execution.background_at = now
            tool_execution.background_reason = reason
            tool_execution.wake_on_finish = True
            _job.finisher = asyncio.create_task(
                self._finish_background_job(
                    _job, tool_name=tool_name, tool_input=tool_input, runtime_ctx=runtime_ctx, inv=inv,
                ),
                name=f"bgtool.finish:{te_id}",
            )
            title = tool_input.get("title") if isinstance(tool_input, dict) else None
            logger.info("[agent] %s %s detached (%s) after %ss", tool_name, te_id, reason, _job.elapsed_s())
            return bg.detached_result(_job, tool_name=tool_name, title=title)

        return await bg.run_attached(
            job,
            self.tool_runner.run(tool, tool_input, runtime_ctx, bg_emit),
            wait_s=wait_s,
            session_maker=self._session_maker,
            on_detach=on_detach,
            agent_sigkill=self.sigkill_event,
        )

    def _turn_is_over(self) -> bool:
        run_over = getattr(self, "_run_over", None)
        return run_over is None or run_over.is_set()

    def _detached_writes_must_wait(self) -> bool:
        """Whether a detached call's row writes must wait for the turn to end:
        in single-writer mode (always on SQLite) the agent's writer is the
        turn's own session until then. Otherwise each write opens its own."""
        if self._turn_is_over():
            return False
        try:
            return bool(self._use_single_write_session())
        except Exception:
            return True

    async def _flush_deferred_events(self, job, tool_name: str, tool_input: dict, inv) -> None:
        """Persist a detached call's deferred streaming events, in order."""
        while job.deferred_events:
            ev = job.deferred_events.pop(0)
            try:
                async with self._single_writer_guard():
                    await self._handle_streaming_event(tool_name, ev, tool_input, inv=inv)
            except Exception:
                logger.warning("[agent] background %s: streaming persistence failed",
                               job.tool_execution_id, exc_info=True)

    def _configure_background_tool_execution(self, tool_execution, observation: dict, tool_output) -> None:
        """The row as the turn persists it at detach: running in background,
        its synthetic result as the summary. No completion time yet."""
        from app.project_manager import ProjectManager

        tool_execution.status = "background"
        tool_execution.success = False
        tool_execution.result_summary = (observation or {}).get("summary")
        tool_execution.result_json = tool_output
        tool_execution.created_step_id = None
        ProjectManager._snapshot_tool_context(tool_execution, tool_output, observation=observation)

    async def _finish_background_job(self, job, *, tool_name: str, tool_input: dict, runtime_ctx: dict, inv) -> None:
        """Wait for a detached call, persist its result as inline, finalize
        the row and wake the agent. Runs after the turn that started it."""
        from app.ai.runner import background as bg
        from app.services.tool_job_service import arm_wake

        te_id = job.tool_execution_id
        try:
            async def _heartbeat():
                await bg.write_row(self._session_maker, te_id, heartbeat_at=bg.utcnow())

            result, error = await bg.watch_detached(job, session_maker=self._session_maker, on_poll=_heartbeat)
            if isinstance(result, dict) and "observation" in result:
                observation = result.get("observation") or {}
                tool_output = result.get("output")
                sub_timings = result.get("sub_timings")
            elif isinstance(result, dict):
                observation, tool_output, sub_timings = result, None, None
            elif job.stop_requested:
                observation = {"success": False, "stopped": True,
                               "summary": f"{tool_name} was stopped by the user."}
                tool_output, sub_timings = None, None
            else:
                message = f"{type(error).__name__}: {error}" if error is not None else "the run ended without a result"
                observation = {"success": False, "summary": f"{tool_name} failed in the background: {message}",
                               "error": {"type": "runtime_error", "message": message}}
                tool_output, sub_timings = None, None
            failed = _observation_failed(observation) or bool(observation.get("stopped"))
            if job.stop_requested and failed:
                status = "stopped"
            else:
                status = "error" if failed else "success"

            # The turn persisted its view of the row (status=background); write
            # only after it, so it can't overwrite the final state.
            try:
                await asyncio.wait_for(job.handoff_done.wait(), timeout=120)
            except asyncio.TimeoutError:
                logger.warning("[agent] background %s: no hand-off from the turn; finalizing anyway", te_id)

            # In single-writer mode the rows are written through the turn's own
            # session: wait for the turn to end, keeping the job's heartbeat
            # fresh meanwhile (the tool is done; the job is not lost).
            while self._detached_writes_must_wait():
                try:
                    await asyncio.wait_for(asyncio.shield(self._run_over.wait()),
                                           timeout=bg.HEARTBEAT_INTERVAL_S)
                except asyncio.TimeoutError:
                    await bg.write_row(self._session_maker, te_id, heartbeat_at=bg.utcnow())
            await self._flush_deferred_events(job, tool_name, tool_input, inv)

            # The same output handling as an inline call (step finalize,
            # query/visualization rows, usage).
            try:
                async with self._single_writer_guard():
                    await self._handle_tool_output(tool_name, tool_input, observation, tool_output, inv=inv)
            except Exception:
                logger.exception("[agent] background %s: output handling failed", te_id)

            success = status == "success"
            created_step_id = resolve_created_step_id(tool_name, observation, inv.current_step_id) if success else None
            created_viz_ids = (observation.get("created_visualization_ids") if success else None)
            _name_query(tool_name, observation, created_step_id, inv.current_query)
            if success and not created_viz_ids and getattr(inv, "current_visualization", None):
                created_viz_ids = [str(inv.current_visualization.id)]
            created_widget_id = observation.get("widget_id") if success else None
            stored_output = tool_output
            if created_step_id and isinstance(tool_output, dict):
                from app.serializers.completion_v2 import project_tool_result_for_ui
                stored_output = project_tool_result_for_ui(tool_output)
            if status == "stopped":
                summary = observation.get("summary") or f"{tool_name} was stopped by the user."
                error_message = "stopped by user"
            else:
                summary = observation.get("summary", "")
                error_message = _observation_error_message(observation)
            await self._persist_background_result(
                te_id, status=status, stored_output=stored_output, summary=summary,
                created_widget_id=created_widget_id, created_step_id=created_step_id,
                created_visualization_ids=created_viz_ids, error_message=error_message,
                sub_timings=sub_timings, observation=observation, progress=job.last_progress,
            )
            logger.info("[agent] background %s %s ended: %s after %ss", tool_name, te_id, status, job.elapsed_s())
        except Exception:
            logger.exception("[agent] background %s: finalize failed", te_id)
            await bg.write_row(
                self._session_maker, te_id, status="error", success=False,
                completed_at=bg.utcnow(), error_message="background finalize failed",
                wake_on_finish=True,
            )
        finally:
            bg.registry.remove(te_id)
            if self.usage_limit_context is not None:
                try:
                    await self.usage_limit_context.flush()
                except Exception:
                    logger.debug("usage flush after background job failed", exc_info=True)
        arm_wake(te_id)

    async def _persist_background_result(
        self, te_id: str, *, status: str, stored_output, summary: str, created_widget_id,
        created_step_id, created_visualization_ids, error_message, sub_timings, observation, progress,
    ) -> None:
        """Finalize the row in a short-lived session (retried on SQLite lock
        contention): the same fields an inline call ends with, plus the
        background status and the final progress."""
        from app.ai.runner import background as bg
        from app.models.tool_execution import ToolExecution
        from app.project_manager import ProjectManager

        delay = 0.25
        for attempt in range(6):
            try:
                async with self._session_maker() as db:
                    te = await db.get(ToolExecution, te_id)
                    if te is None:
                        return
                    ProjectManager._configure_finished_tool_execution(
                        te,
                        result_model=stored_output,
                        summary=summary,
                        created_widget_id=created_widget_id,
                        created_step_id=created_step_id,
                        created_visualization_ids=created_visualization_ids,
                        error_message=error_message,
                        success=status == "success",
                        sub_timings_json=sub_timings,
                        observation=observation,
                    )
                    te.status = status
                    te.heartbeat_at = bg.utcnow()
                    te.wake_on_finish = True
                    if progress:
                        te.progress_json = progress
                    await db.commit()
                return
            except Exception as exc:
                if "locked" in str(exc).lower() and attempt < 5:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 4.0)
                    continue
                raise

    def _track_viz_refinement(
        self,
        task,
        *,
        tool_execution_id: Optional[str],
        step_id: Optional[str],
        visualization_id: Optional[str],
        persist_task: Optional[asyncio.Task],
        provisional_view: Optional[dict] = None,
        provisional_data_model: Optional[dict] = None,
    ) -> None:
        """Take over a create_data inference task handed back by the tool."""
        self._viz_refinements.track(VizRefinement(
            task=task,
            tool_execution_id=tool_execution_id,
            step_id=step_id,
            visualization_id=visualization_id,
            persist_task=persist_task,
            provisional_view=provisional_view if isinstance(provisional_view, dict) else None,
            provisional_data_model=provisional_data_model if isinstance(provisional_data_model, dict) else None,
        ))

    async def _announce_viz_refinement(self, rec: VizRefinement) -> None:
        """SSE ``visualization.refined`` — runs from the watcher task as soon
        as the inference lands, and again after the write commits. In-memory
        only (seq counter + queue put), so it never touches a DB session."""
        if not (self.system_completion and self.current_execution):
            return
        refined = rec.refined
        seq = await self.project_manager.next_seq(None, self.current_execution)
        await self._emit_sse_event(SSEEvent(
            event="visualization.refined",
            completion_id=str(self.system_completion_id),
            agent_execution_id=str(self.current_execution.id),
            seq=seq,
            data={
                "tool_execution_id": rec.tool_execution_id,
                "step_id": rec.step_id,
                "visualization_id": rec.visualization_id,
                "refined": refined,
                "data_model": (rec.result or {}).get("data_model") if refined else None,
                "view": (rec.result or {}).get("view") if refined else None,
            },
        ))

    async def _apply_viz_refinement(self, rec: VizRefinement) -> None:
        """Write a landed refinement in one commit: step data_model,
        visualization view, and the tool execution's result_json and
        context_summary_json (what report loads serve), pending flag cleared.

        Called only from a settle on the loop's own coroutine — in
        single-writer mode the write session IS the loop's session, which no
        background task may use. Raises (nothing modified) when the write
        can't be made yet; the tracker retries it.

        - Postgres: the tool_executions INSERT runs in the background; its
          own retry loop bounds it. The UPDATE needs that row, so a missing
          row raises before anything changes — never a refined step and
          visualization next to a provisional tool result.
        - A chart the user changed after the tool ended (saved axis or chart
          type) is not overwritten: the refinement is dropped for it, and the
          report projection takes the user's stored view.
        """
        from sqlalchemy.orm import load_only
        from sqlalchemy.orm.attributes import flag_modified
        from app.models.visualization import Visualization as _Viz
        from app.schemas.view_schema import ViewSchema as _ViewSchema

        if rec.persist_task is not None and not rec.persist_task.done():
            await asyncio.wait([rec.persist_task], timeout=VIZ_PERSIST_WAIT_S)
            if not rec.persist_task.done():
                raise RuntimeError("tool execution row not persisted yet")
        refinement = rec.result if rec.refined else None
        user_edited = False
        stored_view = None
        stored_dm = None
        async with self._single_writer_guard():
            async with self._writes_session() as db:
                # Reads and checks first: nothing is modified before a raise.
                step_obj = None
                if refinement and rec.step_id:
                    # Only the chart metadata (+ status, read by the Step
                    # after_update hook): Step.data is the full, encrypted
                    # result and nothing here needs it.
                    step_obj = (await db.execute(
                        select(Step).options(lazyload("*"), load_only(Step.id, Step.data_model, Step.status))
                        .where(Step.id == rec.step_id)
                    )).scalar_one_or_none()
                viz_obj = None
                if refinement and rec.visualization_id:
                    viz_obj = (await db.execute(
                        select(_Viz).options(lazyload("*")).where(_Viz.id == rec.visualization_id)
                    )).scalar_one_or_none()
                te_obj = None
                if rec.tool_execution_id:
                    te_obj = (await db.execute(
                        select(ToolExecution).options(lazyload("*")).where(ToolExecution.id == rec.tool_execution_id)
                    )).scalar_one_or_none()
                    if te_obj is None:
                        raise RuntimeError("tool execution row not found")
                if refinement:
                    stored_view = viz_obj.view if viz_obj is not None else None
                    stored_dm = step_obj.data_model if step_obj is not None else None
                    provisional_view = None
                    if rec.provisional_view:
                        try:
                            provisional_view = _ViewSchema(**rec.provisional_view).model_dump(exclude_none=True)
                        except Exception:
                            provisional_view = None
                    user_edited = not stored_chart_still_provisional(
                        stored_view=stored_view,
                        provisional_view=provisional_view,
                        stored_data_model=stored_dm,
                        provisional_data_model=rec.provisional_data_model,
                    )
                try:
                    if refinement and not user_edited:
                        if step_obj is not None:
                            step_obj.data_model = merge_refined_data_model(
                                step_obj.data_model or {}, refinement["data_model"],
                            )
                            db.add(step_obj)
                        if viz_obj is not None and isinstance(refinement.get("view"), dict):
                            viz_obj.view = _ViewSchema(**refinement["view"]).model_dump(exclude_none=True)
                            db.add(viz_obj)
                    if te_obj is not None and isinstance(te_obj.result_json, dict):
                        if user_edited:
                            # Keep the user's chart in what reloads serve.
                            projection = {"data_model": stored_dm, "view": stored_view} if stored_view else None
                        else:
                            projection = refinement
                        te_obj.result_json = apply_refinement_to_result_json(te_obj.result_json, projection)
                        flag_modified(te_obj, "result_json")
                        summary = te_obj.context_summary_json
                        if projection and isinstance(summary, dict):
                            te_obj.context_summary_json = apply_refinement_to_result_json(summary, projection)
                            flag_modified(te_obj, "context_summary_json")
                        db.add(te_obj)
                    await db.commit()
                except Exception:
                    try:
                        await db.rollback()
                    except Exception:
                        pass
                    raise
        logger.info(
            "create_data.viz_refine applied refined=%s user_edited=%s step=%s viz=%s",
            bool(refinement), user_edited, rec.step_id, rec.visualization_id,
        )
        if refinement:
            if user_edited:
                # The browser was told the refinement; give it the user's chart.
                rec.result = {"data_model": stored_dm, "view": stored_view} if stored_view else None
            # Re-announce after the commit: it lands after any provisional
            # block snapshot the background persist emitted, so the live page
            # ends on what the database holds.
            await self._announce_viz_refinement(rec)

    def _defer_viz_inference_for_run(self) -> bool:
        """Whether this run's create_data refines its chart in the background.

        Web report runs only: a chat channel (Slack, Teams, WhatsApp...) sends
        the chart image as soon as the tool block succeeds — before a
        refinement could land — so channel runs keep the inline pass. Same
        test the planner uses for figures (no external platform)."""
        return _viz_inference_deferred() and not self.platform

    async def _viz_barrier(self, tool_name: Optional[str]) -> None:
        """Before an action runs: a tool that may read a chart waits for the
        background refinements already tracked (and their writes), so it
        never reads a provisional chart. create_data / inspect_data don't
        read charts and pass straight through."""
        if tool_name in _TOOLS_INDEPENDENT_OF_VIZ_REFINEMENT:
            return
        await self._settle_viz_refinements(wait=True, reason="pre_tool")

    async def _settle_viz_refinements(self, *, wait: bool, reason: str, timeout_s: Optional[float] = None) -> None:
        """Write the background inferences that landed; with ``wait``, wait
        for (or cancel) the rest first. See app/ai/viz_refinement.py."""
        if not self._viz_refinements.pending:
            return
        _t0 = _time.monotonic()
        try:
            if timeout_s is None:
                applied = await self._viz_refinements.settle(wait=wait)
            else:
                applied = await self._viz_refinements.settle(wait=wait, timeout_s=timeout_s)
        except Exception:
            logger.error("[agent] viz refinement settle failed (%s)", reason, exc_info=True)
            return
        if applied:
            logger.info(
                "create_data.viz_refine settle reason=%s wait=%s applied=%d waited_ms=%.0f",
                reason, wait, applied, (_time.monotonic() - _t0) * 1000.0,
            )

    def _single_writer_guard(self):
        """Serialize a writer against the shared session only when it writes
        through it.

        In single-writer mode (always on SQLite) ``_writes_session()`` yields
        ``self.db``, so parallel tools must take ``_tool_db_lock``. Otherwise
        each writer opens its own short-lived session and never touches
        ``self.db``; holding the lock there only made parallel tools queue
        behind each other's step/visualization persistence (measured on
        Postgres: ~70s of lock hold per three-tool batch).
        """
        if self._use_single_write_session():
            return self._tool_db_lock
        return nullcontext()

    def _use_single_write_session(self) -> bool:
        """Whether this agent run should route writes through the single
        dedicated `self._writes` session (the single-writer architecture
        from docs/design/single-writer-agent-refactor.md).

        Always on for SQLite: SQLite permits only one write transaction at a
        time, so running the agent with multiple concurrent write sessions
        produces "database is locked" and dropped writes — e.g. the create_data
        step finalize (UPDATE steps SET code/data/status) times out against the
        busy_timeout and the step is left an empty draft ("No data to display").
        Single-writer serializes all writes through one connection, which is the
        only correct mode for SQLite. On other backends (Postgres) it remains
        opt-in via BOW_AGENT_SINGLE_WRITE_SESSION.
        """
        if self._is_sqlite_backend():
            return True
        return os.environ.get(
            "BOW_AGENT_SINGLE_WRITE_SESSION", ""
        ).lower() in ("1", "true", "yes")

    def _is_sqlite_backend(self) -> bool:
        """True when the agent's DB sessions are bound to a SQLite engine."""
        try:
            bind = getattr(self._session_maker, "kw", {}).get("bind")
            name = getattr(getattr(bind, "dialect", None), "name", "") or ""
            if name:
                return name == "sqlite"
        except Exception:
            pass
        try:
            from app.settings.config import settings as _settings
            return "sqlite" in (_settings.bow_config.database.get_url() or "").lower()
        except Exception:
            return False

    @asynccontextmanager
    async def _writes_session(self):
        """Yield a session for write operations.

        - When ``BOW_AGENT_SINGLE_WRITE_SESSION`` is on AND ``self._writes``
          is open: yield ``self._writes`` directly (no enter/exit). All
          writers in this run share one session, eliminating the
          multi-session contention that produced silent state corruption.
        - Otherwise: open a fresh short-lived session via
          ``self._session_maker()`` and close it on exit. Mirrors current
          behavior; safe rollback path while phase 2 migrations land.

        Caller responsibilities:
        - Use ``async with self._writes_session() as db: ...``
        - Do NOT close the yielded session yourself in single-writer mode;
          the context manager keeps it open until run completion.
        - Commit explicitly when needed; the manager doesn't auto-commit.
        """
        if self._use_single_write_session() and self._writes is not None:
            yield self._writes
        else:
            async with self._session_maker() as db:
                yield db

    async def _drain_then_signal_answer(self):
        """Drain the answer's background writes, then tell a waiting
        non-streaming caller the answer is saved (``answer_ready``)."""
        try:
            await self._drain_bg_writes()
        finally:
            ev = getattr(self, "answer_ready", None)
            if ev is not None:
                ev.set()

    async def _drain_bg_writes(self, *, timeout_s: float = 10.0):
        """Wait for all scheduled background writes to complete.

        Called before emitting ``completion.finished`` so the API doesn't
        return a "done" signal while writes are still in flight.
        Bounded by ``timeout_s`` to avoid hanging the user-facing response
        on a stuck DB; any tasks still pending after the timeout are
        logged but not awaited further (they continue running on the loop).
        """
        # Pull in the rebuild task too — `completion.finished` shouldn't
        # land before the transcript reflects the latest blocks.
        if self._rebuild_task is not None and not self._rebuild_task.done():
            self._pending_writes.append(self._rebuild_task)
        if not self._pending_writes:
            return
        pending = list(self._pending_writes)
        self._pending_writes = []
        try:
            done, still_pending = await asyncio.wait(
                pending,
                timeout=timeout_s,
                return_when=asyncio.ALL_COMPLETED,
            )
            if still_pending:
                names = [t.get_name() for t in still_pending]
                logger.warning(
                    "[agent.bg_write] drain timeout after %.1fs; %d task(s) still pending: %s",
                    timeout_s, len(still_pending), names,
                )
                # Re-park them so the next drain (or another caller) can wait
                self._pending_writes.extend(still_pending)
        except Exception as exc:
            logger.error("[agent.bg_write] drain failed: %r", exc, exc_info=True)

    async def _finish_rebuilds_before_error(self):
        """Call before saving a turn's final error: a transcript rebuild still
        in flight would put its older copy back over it. A queued follow-up is
        dropped, since a failed turn's content is the error."""
        self._rebuild_pending = False
        await self._drain_bg_writes()

    def _request_rebuild_transcript(self):
        """Coalesced rebuild_completion_from_blocks scheduler.

        Two call sites used to spawn a rebuild task each — once after
        plan_decision was saved, once after tool_execution was saved.
        rebuild_completion_from_blocks reads ALL blocks for the current
        agent execution; the second rebuild fully supersedes the first.
        Under load this doubled the bg-write traffic against the singleton
        pool for no gain.

        Now we keep at most one rebuild task in flight per agent:
          - if no task is running, spawn one immediately
          - if a task is running, set `_rebuild_pending` so the running
            task chains a follow-up after it completes
          - the follow-up captures any state that landed during the
            previous run, so we never miss a request

        Drains via `_drain_bg_writes` so `completion.finished` doesn't
        race ahead of the final transcript build.
        """
        # If a task is already running, just mark that another is wanted.
        if self._rebuild_task is not None and not self._rebuild_task.done():
            self._rebuild_pending = True
            return

        if not self.system_completion or not self.current_execution:
            return

        comp_id = str(self.system_completion_id)
        exec_id = str(self.current_execution.id)

        async def _runner(_loop_index=getattr(self, "_loop_index_marker", None)):
            from app.models.agent_execution import AgentExecution as _AE
            from app.models.completion import Completion as _Comp
            _max_attempts = 4
            for _attempt in range(_max_attempts):
                try:
                    async with self._session_maker() as bg_db:
                        bg_exec = await bg_db.get(_AE, exec_id)
                        bg_comp = await bg_db.get(_Comp, comp_id)
                        if bg_exec and bg_comp:
                            await self.project_manager.rebuild_completion_from_blocks(
                                bg_db, bg_comp, bg_exec
                            )
                    break
                except Exception as exc:
                    if "database is locked" in str(exc).lower() and _attempt < _max_attempts - 1:
                        await asyncio.sleep(2 ** _attempt)
                        continue
                    logger.warning(f"[agent] rebuild_completion failed: {exc!r}")
                    break
            # Chain a follow-up if requests piled up during this run.
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild_task = asyncio.create_task(
                    _runner(), name="agent.rebuild_transcript"
                )

        self._rebuild_task = asyncio.create_task(_runner(), name="agent.rebuild_transcript")

    async def _rebuild_completion_sync_if_single_writer(self) -> bool:
        """Run rebuild_completion_from_blocks synchronously on self._writes.

        Returns True when single-writer mode handled the rebuild (caller
        should skip _request_rebuild_transcript). Returns False in legacy
        mode so the caller falls through to the bg-task scheduler.

        No retry-on-lock loop — by construction nothing else writes to the
        DB while this runs, so the lock is always free.
        """
        if not (self._use_single_write_session() and self._writes is not None):
            return False
        if not self.system_completion or not self.current_execution:
            return True  # claim handled — nothing to rebuild
        try:
            from app.models.agent_execution import AgentExecution as _AE
            from app.models.completion import Completion as _Comp
            sw_exec = await self._writes.get(_AE, str(self.current_execution.id))
            sw_comp = await self._writes.get(_Comp, str(self.system_completion_id))
            if sw_exec and sw_comp:
                await self.project_manager.rebuild_completion_from_blocks(
                    self._writes, sw_comp, sw_exec
                )
        except Exception as _e:
            logger.warning(f"[agent.single_writer] rebuild failed: {_e!r}")
        return True

    def _artifact_check_run_for_execution(self):
        """Run state for the automatic artifact check, or None when this run may
        not use browser_navigate (catalog after report.tools, sub-agent profile)."""
        from app.ai.tools.artifact_verification import ArtifactCheckRun

        names = {d.name for d in getattr(self, "_browser_catalog_candidates", [])}
        profile = getattr(self, "_sub_agent_allowed_tools", None) if getattr(self, "_is_sub_agent", False) else None

        def allowed(tool_name):
            return tool_name in names and (profile is None or tool_name in profile)

        if not allowed("browser_navigate"):
            return None
        execution = getattr(self, "current_execution", None)
        execution_id = str(execution.id) if execution is not None else None
        run = getattr(self, "_artifact_check_run", None)
        if run is None or run.execution_id != execution_id:
            run = ArtifactCheckRun(execution_id=execution_id, smoke_allowed=allowed("browser_act"))
            self._artifact_check_run = run
        return run

    def _is_watched_run(self) -> bool:
        """A person started this turn and is waiting for it.

        Machine turns are marked on the head completion: ``trigger_source``
        (sub-agents, check-ins, waits, eval runs), ``webhook_id`` and
        ``scheduled_prompt_id``. Eval runs are batch work too.
        """
        if getattr(self, "is_eval_run", False):
            return False
        head = getattr(self, "head_completion", None)
        if head is None:
            return True
        return not (
            getattr(head, "trigger_source", None)
            or getattr(head, "webhook_id", None)
            or getattr(head, "scheduled_prompt_id", None)
        )

    async def _release_db_between_steps(self) -> None:
        """Commit the agent's main session so its pooled DB connection is returned
        to the pool during the upcoming long awaits (planner LLM call, tool /
        code execution). Without this the connection sits 'idle in transaction'
        for the whole iteration, and concurrent completions exhaust the pool
        (QueuePool timeout -> 500 / mid-stream 'network error'). The session uses
        expire_on_commit=False so already-loaded ORM objects stay usable, and the
        single-writer model is preserved (still one writer, just committing
        between steps — which on SQLite also releases the WAL writer lock).
        Toggle with BOW_AGENT_RELEASE_DB_BETWEEN_STEPS (default on)."""
        if os.getenv("BOW_AGENT_RELEASE_DB_BETWEEN_STEPS", "1") != "1":
            return
        try:
            await self.db.commit()
        except Exception as e:
            logger.warning(f"[agent] _release_db_between_steps commit failed: {e!r}")

    # ------------------------------------------------------------------
    # Multi-tool dispatch helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _max_actions_per_decision() -> int:
        """Accept-cap: how many tool calls from one planner decision we honor.
        Actions beyond the cap are NOT executed silently dropped — they're
        reported back to the planner as not-executed so it can re-issue them."""
        return _env_int("BOW_AGENT_MAX_ACTIONS_PER_DECISION", 10, 1, 32)

    def _tool_concurrency(self) -> int:
        """In-flight cap for concurrent tool invocations within one decision.
        The org setting `ai_tool_concurrency` governs — it ships at 4, so
        parallel tool calls are ON by default; the BOW_AGENT_TOOL_CONCURRENCY
        env var, when set, overrides it (sandbox/ops escape hatch). The 1 below
        is only the fallback for a missing or unparseable setting. Kept well
        below the process-wide code-exec pool (min(8, cpu*2)) shared by ALL
        completions."""
        if (os.environ.get("BOW_AGENT_TOOL_CONCURRENCY") or "").strip():
            return _env_int("BOW_AGENT_TOOL_CONCURRENCY", 1, 1, 8)
        try:
            settings = getattr(self, "organization_settings", None)
            cfg = settings.get_config("ai_tool_concurrency") if settings else None
            val = int(getattr(cfg, "value", 1) or 1)
        except (TypeError, ValueError):
            val = 1
        return max(1, min(8, val))

    def _step_read_ledger(self, loop_index: int) -> dict:
        """What this step's file reads have shown so far (_read_budget): one
        dict shared by the parallel calls of a step, new for the next step."""
        if getattr(self, "_read_ledger_step", None) != loop_index:
            self._read_ledger_step = loop_index
            self._read_ledger = {"tokens": 0}
        return self._read_ledger

    def _new_invocation_state(self, tool_name: str) -> ToolInvocationState:
        """Fresh per-invocation created-objects scope.

        Tools in _INVOCATION_RESET_TOOLS historically reset
        self.current_query/step/visualization before running; other tools
        inherited whatever the previous tool created. Seed accordingly.
        """
        if tool_name in _INVOCATION_RESET_TOOLS:
            return ToolInvocationState(widget=self.current_widget)
        return ToolInvocationState(
            query=self.current_query,
            step=self.current_step,
            step_id=self.current_step_id,
            visualization=getattr(self, "current_visualization", None),
            widget=self.current_widget,
        )

    def _buffer_transcript_part(self, outcome: dict) -> None:
        """Buffer one finished tool call + its result as typed parts.

        Called from the same place observations are recorded, so it sees every
        dispatched action on every path. Ids come from the provider via
        ``Action.id`` — that is the whole point of the transcript, since
        provider-opaque signatures attach to the issued id. Only a provider
        that supplied no id gets a synthesized one.

        Best-effort: bookkeeping must never break an otherwise-healthy run.
        """
        try:
            if not outcome:
                return
            action = outcome.get("action")
            tool_name = outcome.get("tool_name") or getattr(action, "name", "unknown_tool")
            call_id = getattr(action, "id", None) or (
                f"call_{len(self.transcript.turns)}_{len(self._pending_transcript)}"
            )
            call = ToolCallPart(
                id=call_id,
                tool_name=tool_name,
                args=outcome.get("tool_input") or getattr(action, "arguments", None) or {},
                signature=getattr(action, "signature", None),
                provider_name=getattr(action, "provider", None),
            )
            issued_name = getattr(action, "name", None)
            if issued_name and issued_name != tool_name:
                # Rewritten native call (submit_<list> -> submit_list,
                # mcp__… -> execute_mcp): replay it as the model issued it.
                call.replay_name = issued_name
                call.replay_args = _issued_args(getattr(action, "arguments", None))
            result = build_result_part(
                call_id=call_id,
                tool_name=tool_name,
                observation=outcome.get("observation") or {},
                registry=self.registry,
            )
            self._pending_transcript.append((call, result))
        except Exception:
            logger.exception("transcript part buffer failed")

    def _flush_transcript_batch(self, *, assistant_text: str = None, reasoning: str = None) -> None:
        """Move buffered parts onto the transcript as one turn pair.

        Everything buffered since the last flush belongs to one planner step,
        so it becomes ONE assistant turn with N calls and ONE user turn with N
        results — matching what the provider emitted and what it expects back.
        """
        try:
            pending = self._pending_transcript
            if not pending:
                return
            self._pending_transcript = []
            from app.ai.prehook import call_reason
            _why = call_reason(assistant_text, reasoning)
            for _call, _ in pending:
                _call.why = _why
                _call.said = call_reason(assistant_text, None) or _why
            self.transcript.add_assistant_step(
                text=assistant_text or None, calls=[c for c, _ in pending]
            )
            self.transcript.add_tool_results([r for _, r in pending])
            logger.info(
                "[transcript] +%d call(s) ids=%s turns=%d",
                len(pending), [c.id for c, _ in pending], len(self.transcript.turns),
            )
        except Exception:
            logger.exception("transcript flush failed")

    @staticmethod
    def _batch_failure_rollup(outcomes: list) -> dict:
        """Per-tool failure verdict for one dispatched batch.

        Returns {tool_name: all_actions_failed}. Used by the failure circuit
        breaker so a batch counts as at most ONE failed round per tool — the
        breaker's threshold means consecutive failed planner iterations, and
        any success within the batch resets the streak (matching the serial
        loop, where a later success deleted the counter)."""
        rollup: dict = {}
        for _o in outcomes:
            if not _o or _o.get("skipped"):
                continue
            _tn = _o.get("tool_name")
            _failed = _observation_failed(_o.get("observation"))
            rollup[_tn] = rollup.get(_tn, True) and _failed
        return rollup

    @staticmethod
    def _outcome_ends_run(outcome: dict) -> bool:
        """Whether an action outcome carries a terminal policy decision.

        A skipped outcome means the requested tool did not execute.  It does
        not mean the outcome itself is disposable: a policy may refuse the
        action *and* end the planner loop by setting analysis_complete.
        (The artifact-call budget used to do this; it now returns a plain
        refusal observation instead, so the planner sees it via the batch
        aggregate / <last_observation> and closes the turn in its own words.)
        """
        if not isinstance(outcome, dict):
            return False
        observation = outcome.get("observation")
        return bool(
            isinstance(observation, dict)
            and observation.get("analysis_complete")
        )

    @staticmethod
    def _carry_substantive_observation(prev, new, outcomes: list):
        """Bookkeeping-only steps must not evict the planner's working data.

        A step that ONLY updated notes/memory (solo or batched) previously
        replaced ``last_observation`` with its ack — the create_data preview
        or read_query rows the model was about to answer from vanished into
        the compacted history, forcing a re-read (observed live: create_data
        → edit_note → read_query → edit_note → read_query for one 5-row
        result). When every executed action is bookkeeping and none failed,
        keep the previous substantive observation as last_observation and
        attach the ack to it. Any substantive member, failure, or missing
        previous observation passes the new observation through untouched.
        """
        if not isinstance(new, dict) or not new:
            return new
        names = [o.get("tool_name") for o in (outcomes or []) if not o.get("skipped")]
        if not names or any(n not in _BOOKKEEPING_TOOLS for n in names):
            return new
        if _observation_failed(new) or any(
            _observation_failed(o.get("observation") or {}) for o in outcomes if not o.get("skipped")
        ):
            return new
        if not isinstance(prev, dict) or not prev:
            return new
        carried = {k: v for k, v in prev.items() if k != "bookkeeping_ack"}
        carried["bookkeeping_ack"] = (
            f"{new.get('summary') or 'Notes updated.'} "
            "(Bookkeeping only — the observation above is from your previous step and is still current; "
            "do not re-fetch it.)"
        )
        return carried

    @staticmethod
    def _aggregate_batch_observation(outcomes: list, dropped_actions: list) -> Optional[dict]:
        """Build the planner-facing observation for a dispatched batch.

        Single action, nothing dropped → that action's observation verbatim
        (exact parity with the serial path). Multiple actions → an aggregate
        where SUBSTANTIVE members embed their full observation and
        bookkeeping members (notes/memory) stay as one-line acks. Summaries
        alone made a batched read lose the very rows it fetched while a solo
        call kept them — batching must never yield less data than serial
        calls, or the parallel cadence penalizes the models that follow it.
        Images are hoisted to the top level so the vision-extraction path
        keeps working.
        """
        if not outcomes and not dropped_actions:
            return None
        if len(outcomes) == 1 and not dropped_actions:
            return outcomes[0].get("observation")

        entries = []
        images: list = []
        ok = 0
        failed = 0
        analysis_complete = False
        final_answer = None
        for o in outcomes:
            obs = o.get("observation") or {}
            entry: dict = {
                "tool_name": o.get("tool_name"),
                "summary": obs.get("summary", ""),
            }
            if _observation_failed(obs):
                failed += 1
                err = obs.get("error")
                entry["error"] = err if isinstance(err, (dict, str)) else {
                    "message": _observation_error_message(obs) or "failed"
                }
            else:
                ok += 1
                if o.get("tool_name") not in _BOOKKEEPING_TOOLS:
                    # Full observation (minus hoisted images) — the batch view
                    # must carry the same data a solo call would have.
                    entry["observation"] = {k: v for k, v in obs.items() if k != "images"}
            for key in ("step_id", "widget_id", "query_id", "artifact_id", "created_visualization_ids", "note_id"):
                if obs.get(key):
                    entry[key] = obs[key]
            if isinstance(obs.get("images"), list):
                images.extend(obs["images"])
                # Avoid duplicating large base64 payloads inside the aggregate
                entry["images_provided_as_vision"] = True
                # Take them off the per-action observation too: that dict is
                # the one recorded in the observation history, and only the
                # AGGREGATE gets its images stripped by the vision-extraction
                # path. Left in place, a batched read's base64 was
                # json.dumps'd into <past_observations> on every subsequent
                # iteration — the single-action path never had this leak
                # because there the aggregate IS the recorded observation.
                del obs["images"]
                obs["images_provided_as_vision"] = True
            if obs.get("analysis_complete"):
                analysis_complete = True
                if obs.get("final_answer"):
                    final_answer = obs.get("final_answer")
            entries.append(entry)

        aggregate: dict = {
            "summary": (
                f"Executed {len(outcomes)} tool calls in parallel: "
                f"{ok} succeeded, {failed} failed"
            ),
            "parallel_actions": entries,
        }
        if failed and ok == 0:
            # Only mark the whole batch as failed when EVERY action failed —
            # a partial failure keeps per-action errors in parallel_actions so
            # the planner retries just those, and _observation_failed() stays
            # False for the batch (otherwise one flaky call out of ten would
            # trip the per-tool failure circuit breaker on every iteration).
            aggregate["error"] = {
                "code": "parallel_all_failed",
                "message": f"All {len(outcomes)} parallel tool calls failed; see parallel_actions",
            }
        if images:
            aggregate["images"] = images
        if analysis_complete:
            aggregate["analysis_complete"] = True
            if final_answer:
                aggregate["final_answer"] = final_answer
        if dropped_actions:
            aggregate["not_executed"] = [
                {
                    "tool_name": getattr(a, "name", "unknown"),
                    "note": "dropped by the per-decision action cap — re-issue if still needed",
                }
                for a in dropped_actions
            ]
        return aggregate

    def _action_timeout_s(self, tool_name: str) -> Optional[float]:
        """The most one action may take, or None (no limit), counted from the
        end of the barrier that waits for earlier charts (which gets
        _ACTION_TIMEOUT_MARGIN_S of its own). The tool's own hard limit, as
        the ToolRunner computes it, plus _ACTION_TIMEOUT_MARGIN_S for the work
        around the tool, so a slow tool always hits the ToolRunner's timeout
        first. BOW_AGENT_ACTION_TIMEOUT_S
        overrides it for every tool; 0 disables it."""
        raw = (os.environ.get("BOW_AGENT_ACTION_TIMEOUT_S") or "").strip()
        if raw:
            try:
                value = float(raw)
            except ValueError:
                logger.warning("[agent] BOW_AGENT_ACTION_TIMEOUT_S=%r is not a number; using the computed limit", raw)
            else:
                return value if value > 0 else None
        hard = 300.0
        policy = getattr(getattr(self, "tool_runner", None), "timeout", None)
        if policy is not None:
            hard = float(max(policy.hard_timeout_s, policy.start_timeout_s + policy.idle_timeout_s))
        registry = getattr(self, "registry", None)
        if registry is not None:
            try:
                meta = registry.get_metadata(tool_name)
                hard = max(hard, float(getattr(meta, "timeout_seconds", 0) or 0))
                # A call that may detach runs attached under its background
                # budget (ToolRunner: _background_hard_timeout_s).
                if getattr(meta, "backgroundable", False) and self._background_allowed_for_run():
                    hard = max(hard, float(getattr(meta, "max_background_s", 1800) or 1800))
            except Exception:
                logger.debug("[agent] action timeout: no metadata for %s", tool_name, exc_info=True)
        return hard + _ACTION_TIMEOUT_MARGIN_S

    async def _run_action_with_timeout(self, tool_index: int, action, block_id, inv, run) -> dict:
        """Run one action through ``run(tool_index, action, block_id, inv)``,
        stopping it if it has not returned within _action_timeout_s.

        A stopped action is not lost and does not hold the run:
        - the log gets one ERROR line naming the tool, the block, the stage it
          was stuck in and the exact await chain it was blocked on;
        - its block and tool row are closed as errors (in a fresh session:
          the shared one may be what is stuck), and the browser is told;
        - the planner gets an ``action_timeout`` error observation and goes on.
        """
        budget = self._action_timeout_s(action.name)
        if not budget:
            return await run(tool_index, action, block_id, inv)
        loop = asyncio.get_running_loop()
        started = loop.time()
        task = asyncio.ensure_future(run(tool_index, action, block_id, inv))
        # Two deadlines: the barrier before the action (waiting for earlier
        # charts to be saved) gets the margin on its own, and the action's
        # budget counts from when the barrier is through, so a long barrier
        # never eats into a slow-but-healthy tool's time.
        try:
            while True:
                run_started = getattr(inv, "run_started_at", None)
                deadline = (run_started + budget) if run_started is not None else (
                    started + min(budget, _ACTION_TIMEOUT_MARGIN_S))
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                done, _ = await asyncio.wait({task}, timeout=remaining)
                if done:
                    return task.result()
        except asyncio.CancelledError:
            task.cancel()
            raise

        stage = getattr(inv, "stage", None)
        stage_label = _action_stage_label(stage)
        elapsed = loop.time() - started
        waited = _format_duration(elapsed)
        self._action_timeouts = getattr(self, "_action_timeouts", 0) + 1
        chain = _await_chain(task)
        report_id = str(getattr(self, "report_id", "") or "") or None
        completion_id = str(getattr(self, "system_completion_id", "") or "") or None
        logger.error(
            "[agent] ACTION TIMEOUT: %s did not finish within %s and is being stopped. "
            "Stuck while %s (stage=%s). action_index=%s block=%s report=%s completion=%s. "
            "The run continues without this action's result. Blocked at (outermost call first):\n    %s",
            action.name, waited, stage_label, stage, tool_index, block_id, report_id, completion_id,
            "\n    ".join(chain) or "<no await chain>",
        )
        task.cancel()
        try:
            await asyncio.wait({task}, timeout=_ACTION_CANCEL_GRACE_S)
        except asyncio.CancelledError:
            raise
        if task.done() and not task.cancelled() and task.exception() is None:
            # It finished in the moment we cancelled it: keep the real result.
            logger.warning("[agent] %s finished just as it timed out; keeping its result", action.name)
            return task.result()
        if not task.done():
            logger.error(
                "[agent] ACTION TIMEOUT: %s did not stop within %.0fs of being cancelled; "
                "leaving it behind (it no longer blocks the run).",
                action.name, _ACTION_CANCEL_GRACE_S,
            )
            abandoned = getattr(self, "_abandoned_action_tasks", None)
            if abandoned is None:
                abandoned = self._abandoned_action_tasks = set()
            abandoned.add(task)
            task.add_done_callback(abandoned.discard)

        user_message = (
            f"This step was stopped because it did not finish within {waited}. "
            f"It was stuck while {stage_label}. The run continued without its result."
        )
        error = {
            "code": "action_timeout",
            "message": user_message,
            "stage": stage,
            "timeout_seconds": int(round(elapsed)),
        }
        closed = None
        try:
            closed = await self._close_timed_out_action(
                tool_index=tool_index, action=action, block_id=block_id,
                message=user_message, error=error,
            )
        except Exception:
            logger.exception(
                "[agent] ACTION TIMEOUT: could not mark block %s as failed; it may show as in progress "
                "until the run ends", block_id,
            )
        if closed and closed.get("tool_was_finished"):
            planner_summary = (
                f"{action.name} ran, but the step got stuck afterwards while {stage_label} and was stopped "
                f"after {waited}. Its result was NOT delivered to you. If you still need it, call "
                f"{action.name} again."
            )
        else:
            planner_summary = (
                f"{action.name} did not finish within {waited} and was stopped (stuck while {stage_label}). "
                f"It produced no result. If you still need it, call {action.name} again; if it times out "
                f"again, continue without it and tell the user which part is missing."
            )
        error["retry_allowed"] = self._action_timeouts < _ACTION_TIMEOUTS_BEFORE_GIVING_UP
        if not error["retry_allowed"]:
            # A timed-out action is skipped, so the per-tool failure breakers
            # never see it: without this the planner could retry a step that
            # hangs every time until the step limit, one full budget each.
            planner_summary += (
                f" {self._action_timeouts} steps of this run have now got stuck, so the cause is not "
                f"going away: do NOT call {action.name} or any other tool again in this run. Finish "
                f"now: tell the user what was completed and which part is missing because steps kept "
                f"getting stuck."
            )
        return {
            "index": tool_index,
            "tool_name": action.name,
            "tool_input": getattr(action, "arguments", None),
            "action": action,
            "skipped": True,
            "inv": None,
            "observation": {"success": False, "summary": planner_summary, "error": error},
        }

    async def _close_timed_out_action(self, *, tool_index: int, action, block_id, message: str, error: dict) -> Optional[dict]:
        """Close a timed-out action's block and tool row as errors and push
        the block to the browser. Uses a fresh, time-boxed session: the
        agent's shared one may be exactly what the action is stuck on.

        The tool row is the one the action started (by plan decision and
        action index) or, when it never got that far, a new error row, so the
        block shows a tool card with the reason instead of an empty
        "Planning (action)". A row the tool already finished is kept as is.
        """
        if not block_id:
            return None
        from app.models.completion_block import CompletionBlock

        async def _write() -> Optional[dict]:
            async with self._session_maker() as session:
                block = await session.get(CompletionBlock, str(block_id))
                if block is None:
                    return None
                now = datetime.utcnow()
                te = None
                if block.tool_execution_id:
                    te = await session.get(ToolExecution, block.tool_execution_id)
                if te is None and block.plan_decision_id:
                    te = (await session.execute(
                        select(ToolExecution)
                        .where(ToolExecution.plan_decision_id == block.plan_decision_id,
                               ToolExecution.action_index == tool_index)
                        .order_by(ToolExecution.created_at.desc())
                        .limit(1)
                    )).scalars().first()
                if te is None:
                    args = getattr(action, "arguments", None)
                    execution = getattr(self, "current_execution", None)
                    te = ToolExecution(
                        id=str(_uuid_mod.uuid4()),
                        agent_execution_id=block.agent_execution_id or str(getattr(execution, "id", "")),
                        plan_decision_id=block.plan_decision_id,
                        tool_name=action.name,
                        tool_action=getattr(action, "type", None) or "tool_call",
                        arguments_json=args if isinstance(args, dict) else {},
                        action_index=tool_index,
                        provider_call_id=getattr(action, "id", None),
                        provider_name=getattr(action, "provider", None),
                        started_at=block.started_at or now,
                        status="in_progress",
                        success=False,
                    )
                    session.add(te)
                tool_was_finished = te.status in ("success", "error", "stopped", "background")
                if not tool_was_finished:
                    te.status = "error"
                    te.success = False
                    te.completed_at = now
                    if te.started_at:
                        te.duration_ms = (now - te.started_at).total_seconds() * 1000.0
                    te.result_summary = message
                    te.error_message = message
                    te.result_json = {"success": False, "summary": message, "error": error}
                block.tool_execution_id = str(te.id)
                block.title = f"{(block.title or 'Planning (action)').split(' →')[0]} → {te.tool_name}"
                block.status = "error"
                block.completed_at = now
                if block.started_at:
                    block.duration_ms = (now - block.started_at).total_seconds() * 1000.0
                await session.commit()
                schema = None
                try:
                    await session.refresh(block)
                    schema = await serialize_block_v2(session, block)
                except Exception:
                    logger.warning("[agent] timed-out block %s: serialize failed", block_id, exc_info=True)
                return {"tool_execution_id": str(te.id), "tool_was_finished": tool_was_finished, "block": schema}

        closed = await asyncio.wait_for(_write(), timeout=_ACTION_CLOSE_WRITE_TIMEOUT_S)
        if closed and closed.get("block") is not None:
            try:
                seq = await self.project_manager.next_seq(self.db, self.current_execution)
                await self._emit_sse_event(SSEEvent(
                    event="block.upsert",
                    completion_id=str(self.system_completion_id),
                    agent_execution_id=str(self.current_execution.id),
                    seq=seq,
                    data={"block": closed["block"].model_dump()},
                ))
            except Exception:
                logger.warning("[agent] timed-out block %s: block.upsert emit failed", block_id, exc_info=True)
        return closed

    async def _dispatch_action_batch(self, actions_list: list, block_ids: list, run_one) -> list:
        """Dispatch one decision's actions through `run_one`, serially or
        concurrently, returning outcomes in ACTION order.

        run_one(tool_index, action, block_id, inv) -> outcome dict.

        Concurrency policy:
        - cap comes from the ai_tool_concurrency org setting (env override);
        - a batch containing any tool outside _PARALLEL_SAFE_TOOLS runs
          serial regardless of the cap (unaudited side-effects);
        - same-source actions overlap freely. A per-source lock used to
          serialize them on the assumption that the shared client object
          might not be thread-safe; a sweep of the connector clients showed
          execute_query opens a fresh connection (or issues a fresh HTTP
          request) per call, and same-source queries already run
          concurrently across completions with no coordination — so the
          lock guarded nothing and made single-source workspaces (the
          common case) fully serial. Any genuinely stateful client (one
          that keeps a connection shared between calls) must guard internally.
        - a crashed action becomes an error outcome, never a lost one;
        - an action that does not return within its budget is stopped and
          becomes an error outcome too (_run_action_with_timeout), so one
          stuck action can never hold the whole run.
        """
        concurrency = 1
        if len(actions_list) > 1:
            concurrency = self._tool_concurrency()
            if any(a.name not in _PARALLEL_SAFE_TOOLS for a in actions_list):
                concurrency = 1

        async def _barrier_then_run(_ti: int, _act, _bid, _inv):
            # Per action, not per batch: in [create_data, read_query] the
            # refinement only exists once create_data has run.
            _set_action_stage(_inv, "waiting_for_charts")
            await self._viz_barrier(_act.name)
            _set_action_stage(_inv, "checking_call")
            if isinstance(_inv, ToolInvocationState):
                _inv.run_started_at = asyncio.get_running_loop().time()
            return await run_one(_ti, _act, _bid, _inv)

        outcomes: list = []
        if concurrency <= 1:
            for _ti, _act in enumerate(actions_list):
                if self.sigkill_event.is_set():
                    break
                _outcome = await self._run_action_with_timeout(
                    _ti, _act,
                    block_ids[_ti] if _ti < len(block_ids) else None,
                    self._new_invocation_state(_act.name),
                    _barrier_then_run,
                )
                outcomes.append(_outcome)
                # Serial chaining parity: adopt this action's created
                # objects immediately so the NEXT action in the batch
                # seeds from them (old for-loop behavior). Concurrent
                # batches intentionally all seed from pre-batch state.
                if not _outcome.get("skipped"):
                    self._adopt_invocation_outcomes([_outcome])
            return outcomes

        logger.info(
            "[agent] dispatching %d tool calls concurrently (cap=%d): %s",
            len(actions_list), concurrency,
            ", ".join(a.name for a in actions_list),
        )
        sem = asyncio.Semaphore(concurrency)

        async def _guarded(_ti: int, _act, _bid):
            async with sem:
                if self.sigkill_event.is_set():
                    return {
                        "index": _ti, "tool_name": _act.name,
                        "tool_input": getattr(_act, "arguments", None),
                        "action": _act, "skipped": True, "inv": None,
                        "observation": {"summary": "Stopped before execution", "stopped": True},
                    }
                # The budget starts once the action holds a slot: time spent
                # queued behind its siblings is not the action's own.
                return await self._run_action_with_timeout(
                    _ti, _act, _bid, self._new_invocation_state(_act.name), _barrier_then_run,
                )

        results = await asyncio.gather(
            *(
                _guarded(_ti, _act, block_ids[_ti] if _ti < len(block_ids) else None)
                for _ti, _act in enumerate(actions_list)
            ),
            return_exceptions=True,
        )
        for _ti, _res in enumerate(results):
            if isinstance(_res, BaseException):
                logger.error(f"[agent] concurrent action {_ti} crashed: {_res!r}", exc_info=_res)
                outcomes.append({
                    "index": _ti,
                    "tool_name": actions_list[_ti].name,
                    "tool_input": getattr(actions_list[_ti], "arguments", None),
                    "action": actions_list[_ti],
                    "skipped": True,
                    "inv": None,
                    "observation": {
                        "summary": f"Tool '{actions_list[_ti].name}' crashed: {_res}",
                        "error": {"code": "runtime_error", "message": str(_res)},
                    },
                })
            else:
                outcomes.append(_res)
        return outcomes

    def _adopt_invocation_outcomes(self, outcomes: list) -> None:
        """Fold per-invocation created-object state back onto the agent, in
        action order, so cross-iteration readers (next runtime_ctx, artifact
        tools, follow-ups) keep the legacy "current = latest created" view."""
        if any(o.get("tool_name") in _INVOCATION_RESET_TOOLS for o in outcomes):
            # Mirror the old pre-action reset: a reset-scope tool ran, so a
            # stale step from a previous iteration must not survive the batch.
            self.current_query = None
            self.current_step = None
            self.current_step_id = None
            self.current_visualization = None
        for o in outcomes:
            inv = o.get("inv")
            if inv is None:
                continue
            if inv.current_query is not None:
                self.current_query = inv.current_query
            if inv.current_step is not None:
                self.current_step = inv.current_step
            if inv.current_step_id is not None:
                self.current_step_id = inv.current_step_id
            if inv.current_visualization is not None:
                self.current_visualization = inv.current_visualization
            if inv.current_widget is not None:
                self.current_widget = inv.current_widget

    def _presence(self, started: bool) -> None:
        """A dashboard this conversation edits shows its other editors that
        the agent is at work (collab01). Detached: a separate session's
        write must never wait on this run's own transaction."""
        try:
            if not self.report or self._is_sub_agent:
                return
            from app.core import fire_and_forget
            from app.services import dashboard_presence

            completion_id = str(self.system_completion_id) if getattr(self, "system_completion_id", None) else None
            if started:
                user_id = str(getattr(self.head_completion, "user_id", "") or "")
                if user_id:
                    fire_and_forget.spawn(dashboard_presence.agent_started(str(self.report_id), user_id, completion_id))
            else:
                fire_and_forget.spawn(dashboard_presence.agent_finished(str(self.report_id), completion_id))
        except Exception:
            pass

    async def main_execution(self):
        from app.data_sources.clients.bow_client import install_bow_client
        self._presence(True)
        from app.models.user import User as BowUser
        bow_user = await self.db.get(BowUser, str(self.head_completion.user_id)) if self.head_completion and self.head_completion.user_id else None
        await install_bow_client(self.db, self.organization, bow_user, self.report, self.clients, mode=self.mode, allow_saved=False, writer_lock=self._tool_db_lock)
        from app.data_sources.clients.bow_client import monitoring_hint
        self._monitoring_hint = await monitoring_hint(self.db, self.organization, bow_user, self.mode, self.clients,
                                                     self.organization_settings)
        # Single-writer mode: route all migrated writers through self.db
        # (the agent's existing main session) via self._writes_session().
        # We deliberately do NOT open a separate session — that would
        # create two concurrent writers (self.db for plan_decision /
        # block_upsert / completion status, plus the new session) which
        # contend on the SQLite WAL writer lock and produce the same
        # silent state corruption the refactor is meant to eliminate.
        # Reusing self.db means every write in the main coroutine is
        # serialized through one connection — the only writer in flight
        # at a time. Legacy mode keeps self._writes=None so writers fall
        # back to opening fresh short-lived sessions.
        if self._use_single_write_session():
            self._writes = self.db
        # Stamp ambient attribution for every LLM call made during this run so
        # the Cost console can break spend down by user / report / data source.
        # data_source_id is stamped only when the report has exactly one source
        # (unambiguous); multi-source reports are split across their sources at
        # query time via the report join. Snapshotting happens at record time
        # (see app.ai.llm.usage_attribution), so this also covers tool LLM calls
        # and the worker-thread judge (asyncio.to_thread copies the context).
        _attr_org = str(getattr(self.organization, "id", "") or "") or None
        _attr_user = str(getattr(self.head_completion, "user_id", "") or "") or None
        _attr_report = str(self.report_id) if self.report else None
        _single_ds = self.data_sources[0] if len(self.data_sources) == 1 else None
        _attr_ds = str(getattr(_single_ds, "id", "")) if _single_ds is not None else None
        # When the run started under the Auto router, stamp every LLM usage
        # record with routed=True and the baseline (default) model id so the
        # cost console can compute realized savings (see app.ai.model_router).
        _attr_routed = bool(self._routing_meta.get("routed"))
        _attr_baseline = self._routing_meta.get("baseline_model_id") if _attr_routed else None
        # Per-agent PII policies (app.ai.llm.pii.policy, for_call): every agent
        # whose data or context can reach this run's prompts. One list object,
        # shared by every snapshot of this attribution, that only grows:
        # agents attached mid-run are added (_extend_pii_agent_scope), never
        # removed, so a policy can't fall away while its data is in context.
        self._pii_agent_scope: list = []
        self._extend_pii_agent_scope(
            [*(self.data_sources or []), *(getattr(self, "_signin_candidates", None) or []),
             *((getattr(self.report, "data_sources", None) or []) if self.report else [])]
        )
        # Earlier turns reloaded into this run may carry rows from agents since
        # detached: their policies keep applying. None = the history's
        # provenance is incomplete, so the scope is left unknown (every agent
        # policy applies). See app.ai.llm.pii.history_scope.
        _pii_scope_known = True
        if self.report:
            from app.ai.llm.pii.history_scope import historical_agent_ids
            _hist = await historical_agent_ids(
                self.db, str(self.report_id), exclude_completion_id=self.system_completion_id
            )
            if _hist is None:
                _pii_scope_known = False
            else:
                self._extend_pii_agent_scope(_hist)
        _attribution = {
            "organization_id": _attr_org,
            "user_id": _attr_user,
            "report_id": _attr_report,
            "data_source_id": _attr_ds,
            "routed": _attr_routed,
            "baseline_model_id": str(_attr_baseline) if _attr_baseline else None,
        }
        if _pii_scope_known:
            _attribution["data_source_ids"] = self._pii_agent_scope
        _attribution_token = set_usage_attribution(_attribution)
        # Tag the warehouse queries this run sends (Snowflake QUERY_TAG, see
        # app/data_sources/query_tag.py) with the run's reply completion, so a
        # warehouse admin can find this exact turn. Org/user/report/run id come
        # from the usage attribution above.
        _query_tag_token = set_query_tag_scope(
            source="agent_eval" if getattr(self, "is_eval_run", False) else "agent",
            completion_id=str(self.system_completion_id) if self.system_completion_id else None,
        )
        # Whether someone is watching this run: a full connection fails a
        # watched query fast (BOW_QUERY_SLOT_WAIT_SECONDS) but lets a scheduled,
        # webhook, check-in or sub-agent run queue for its whole query timeout.
        _slot_attribution_token = _query_executions.set_attribution(interactive=self._is_watched_run())
        # Stamp the caller's identity for LLM header injection: providers with
        # header_injection rules (additional_config) resolve user.email /
        # membership.attr:* against this when their clients are constructed, so
        # gateways can attribute cost per user. Same ambient-contextvar approach
        # as usage attribution — LLM() is called from ~20 sites that never see
        # the user object.
        _identity_token = None
        _id_user = getattr(self.head_completion, "user", None) if self.head_completion else None
        _id_agent_name = agent_name_for_report(self.report, self._question_agent_pool())
        if _id_user is None and _id_agent_name:
            _identity_token = set_llm_identity(IdentityContext(agent_name=_id_agent_name))
        if _id_user is not None:
            _id_role, _id_attrs = "", {}
            try:
                from app.models.membership import Membership
                _id_row = (await self.db.execute(
                    select(Membership.role, Membership.profile_attributes).where(
                        Membership.user_id == _id_user.id,
                        Membership.organization_id == self.organization.id,
                    )
                )).first()
                if _id_row is not None:
                    _id_role = _id_row[0] or ""
                    _id_attrs = dict(_id_row[1] or {})
            except Exception:
                logger.warning("[headers] membership lookup for identity stamp failed", exc_info=True)
            _identity_token = set_llm_identity(IdentityContext(
                email=getattr(_id_user, "email", "") or "",
                name=getattr(_id_user, "name", "") or "",
                user_id=str(getattr(_id_user, "id", "") or ""),
                role=_id_role,
                attributes=_id_attrs,
                agent_name=_id_agent_name,
            ))
            # Identity headers resolve per request (header_injection), so
            # clients built in __init__ pick up the enriched identity too.
            logger.debug("[headers] identity stamped (role=%r attrs=%d)", _id_role, len(_id_attrs))
        # agent.name for this question: starts at the chat's choice and follows
        # the agents its tools fetch data from (see QuestionAgents).
        self._question_agents = QuestionAgents(_id_agent_name)
        if _identity_token is None:
            # Own a token so mid-run agent.name stamps unwind with the run.
            _identity_token = set_llm_identity(get_llm_identity())
        try:
            import time as _time
            # Anchor the run clock that self._mlog() reports elapsed against.
            self._run_t0 = _time.monotonic()
            _mlog = self._mlog

            # Start agent execution tracking
            self.current_execution = await self.project_manager.start_agent_execution(
                self.db,
                completion_id=str(self.system_completion_id),
                organization_id=str(self.organization.id),
                user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                report_id=str(self.report_id) if self.report else None,
                build_id=self.build_id,
                is_eval_run=self.is_eval_run,
            )
            self._content_private = bool(getattr(self.current_execution, "content_private", False))
            if getattr(self.report, "agent_folder_id", None):
                self.current_execution.starting_folder_ids = report_folder_ids(self.report)
                self.current_execution.starting_folder_id = self.report.agent_folder_id
                await self.db.commit()
            await self._record_exposure()
            # Sub-agent child: bind the execution to its row, narrow the catalog to
            # the profile, and load the budget. Must precede the first planner call.
            if self._is_sub_agent:
                await self._bind_sub_agent()
            # Usage records written from here on carry the run id (see
            # app.ai.llm.usage_attribution) so cost/tokens roll up per run.
            try:
                set_usage_attribution({
                    **get_usage_attribution(),
                    "agent_execution_id": str(self.current_execution.id),
                })
            except Exception:  # noqa: BLE001 — attribution is best-effort
                pass
            _mlog("execution_tracking_started")

            # Resolve any pinned connector file references for this report into
            # fresh, per-user session files (A3). Best-effort — never block the run.
            try:
                await self._resolve_file_references()
            except Exception as e:
                logger.warning(f"file reference resolution failed: {e}")
            _mlog("file_references_resolved")

            # Telemetry in background (non-blocking)
            asyncio.create_task(self._capture_telemetry_background(
                "agent_execution_started",
                {
                    "agent_execution_id": str(self.current_execution.id),
                    "report_id": str(self.report_id) if self.report else None,
                    "model_id": telemetry_model_id(self.model.model_id) if self.model else None,
                },
            ))

            # Extract user prompt early for intelligent instruction search
            prompt_text = self.head_completion.prompt.get("content", "") if self.head_completion.prompt else ""

            # Bind the usage context to this loop before anything offloads an
            # LLM call to a worker thread. Done here as well as in
            # _start_title_generation so it lands before any tool derives a
            # child context (for_source copies `loop` at derivation time).
            self._bind_usage_context_loop()
            await self._resolve_response_language()
            # Load the usage quota while the context is built, not at the
            # first model call (its own session, so it runs alongside).
            _ulc = getattr(self, "usage_limit_context", None)
            if _ulc is not None and hasattr(_ulc, "prefetch"):
                self._usage_prefetch_task = asyncio.create_task(_ulc.prefetch(), name="agent.usage_prefetch")
            # Open the provider connection now, while the context is built,
            # so the first planner call does not wait for TCP + TLS.
            _planner_llm = getattr(getattr(self, "planner", None), "llm", None)
            if _planner_llm is not None and hasattr(_planner_llm, "preconnect"):
                self._preconnect_task = asyncio.create_task(_planner_llm.preconnect(), name="agent.llm_preconnect")

            # Title the report from that prompt right now, in parallel with
            # context priming and planning, instead of after the run (see
            # _start_title_generation). Awaited in the finally below.
            self._start_title_generation(prompt_text)

            # Resolve extended-thinking effort once per completion. Order:
            #   per-completion prompt.reasoning_effort > trigger words > model.config.reasoning_effort > "off"
            # Each provider adapter translates the shared effort configuration.
            _per_completion_effort = (
                self.head_completion.prompt.get("reasoning_effort")
                if self.head_completion.prompt else None
            )
            _model_default_effort = None
            try:
                _mcfg = getattr(self.model, "config", None) or {}
                if isinstance(_mcfg, dict):
                    _model_default_effort = _mcfg.get("reasoning_effort")
            except Exception:
                _model_default_effort = None
            self._reasoning_effort = _resolve_reasoning_effort(
                per_completion=_per_completion_effort,
                prompt_text=prompt_text,
                model_default=_model_default_effort,
            )
            _model_id = getattr(self.model, "model_id", None) if self.model else None
            self._thinking_config = _effort_to_thinking_config(self._reasoning_effort, _model_id)
            # Snapshot the resolved setting on this answer, independent of later
            # composer/report changes, and expose it during the live run.
            self.system_completion.prompt = {
                **(self.system_completion.prompt or {}),
                "reasoning_effort": self._reasoning_effort,
            }
            await self.db.commit()
            await self._emit_sse_event(SSEEvent(
                event="completion.effort", completion_id=str(self.system_completion_id),
                data={"reasoning_effort": self._reasoning_effort},
            ))
            logger.info(
                "[agent] reasoning_effort resolved=%s thinking=%s model=%s "
                "(per_completion=%s trigger=%s model_default=%s)",
                self._reasoning_effort,
                self._thinking_config,
                _model_id,
                _per_completion_effort,
                _detect_thinking_trigger(prompt_text),
                _model_default_effort,
            )

            # Scope the standing <instructions> block to the roster's focus
            # BEFORE priming, so a report over many agents doesn't force-load
            # every agent's always-on instructions on a trivial turn. Globals are
            # always kept by the builder; this only bounds agent-attached ones.
            try:
                if getattr(self.context_hub, "instruction_builder", None) is not None:
                    self.context_hub.instruction_builder.data_source_ids = (
                        self._resolve_instruction_scope_ids()
                    )
            except Exception:
                logger.exception("initial instruction scope failed; leaving full scope")

            # Prime static and refresh warm in parallel for faster startup
            # Pass prompt_text to enable intelligent instruction search
            try:
                self.context_hub.message_builder.use_durable_transcript = True
                self.context_hub.message_builder.live_completion_id = (
                    str(self.system_completion_id) if self.system_completion_id else None
                )
                # A scheduled run re-fetches live data each time: earlier runs'
                # results replay as digests, so the prompt stays flat run over run.
                self.context_hub.message_builder.durable_digest_prior_results = bool(
                    getattr(self.head_completion, "scheduled_prompt_id", None)
                )
            except Exception:
                pass
            with tracer.start_as_current_span("agent.context_initial_load") as span:
                span.set_attribute("agent.context.phase", "initial_prime_and_refresh")
                if self.report is not None:
                    span.set_attribute("report.id", str(self.report_id))
                await asyncio.gather(
                    self.context_hub.prime_static(query=prompt_text),
                    self.context_hub.refresh_warm(),
                )
            _mlog("context_primed")
            # MessageContextBuilder already fetched the detailed window's
            # blocks and bounded tool projections. Adopt the native turns it
            # assembled from that same query before the first planner call;
            # this is the cross-completion/process handoff and adds no query or
            # commit to startup.
            try:
                durable_transcript = (
                    None if self._is_sub_agent  # a child starts with an empty history: no parent turns, no siblings
                    else self.context_hub.message_builder.get_durable_transcript()
                )
                if durable_transcript is not None and durable_transcript.turns:
                    self.transcript.turns.extend(durable_transcript.turns)
                    self.transcript.history_turn_count = len(self.transcript.turns)
                    logger.info(
                        "[transcript] rehydrated %d durable turn(s) before execution=%s",
                        len(durable_transcript.turns),
                        self.current_execution.id,
                    )
            except Exception:
                logger.exception("durable transcript rehydration failed; using legacy context")
            # Pre-hook decisions that shape the run-start context: the agent
            # focus and which earlier results stay in full (app.ai.prehook).
            # Before the first render, so nothing is rendered twice.
            _custom = await self._start_custom_decisions(0, prompt_text)
            await self._run_prehook_context_decisions(prompt_text)
            await self._finish_custom_decisions(_custom, 0)
            # After the agent pick: instructions are scoped to the agents in play.
            await self._run_prehook_instructions(prompt_text)
            view = self.context_hub.get_view()
            # Token metadata update in background (non-blocking)
            asyncio.create_task(self._update_context_token_metadata_background(view))
            
            # Instruction usage is bookkeeping: recorded once the turn is done
            # (_flush_instruction_usage), not before the first model call,
            # where the single-writer session made it a ~50 ms wait.
            if view.static.instructions and view.static.instructions.items:
                self._pending_instruction_usage = list(view.static.instructions.items)
                # Emit instructions.context SSE so frontend knows which instructions were loaded
                try:
                    seq_inst = await self.project_manager.next_seq(self.db, self.current_execution)
                    await self._emit_sse_event(SSEEvent(
                        event="instructions.context",
                        completion_id=str(self.system_completion_id),
                        agent_execution_id=str(self.current_execution.id),
                        seq=seq_inst,
                        data={
                            "source": "context_build",
                            "instructions": [
                                {
                                    "id": item.id,
                                    "title": item.title or (item.text[:60].split('\n')[0] if item.text else None),
                                    "category": item.category,
                                    "load_mode": item.load_mode,
                                    "load_reason": item.load_reason,
                                    "source_type": item.source_type,
                                }
                                for item in view.static.instructions.items
                            ],
                        }
                    ))
                except Exception:
                    pass
                # Persist loaded instructions metadata on system completion for hydration on refresh
                try:
                    from sqlalchemy.orm.attributes import flag_modified
                    _li = [
                        {"id": item.id, "load_mode": item.load_mode, "load_reason": item.load_reason}
                        for item in view.static.instructions.items
                    ]
                    comp_data = self.system_completion.completion if isinstance(self.system_completion.completion, dict) else {}
                    comp_data["loaded_instructions"] = _li
                    self.system_completion.completion = comp_data
                    flag_modified(self.system_completion, "completion")
                except Exception:
                    pass

            # Build slim context snapshot with only usage tracking (excludes full schemas/instructions)
            context_view_data = self._build_slim_context_snapshot(view, top_k_schema=self.top_k_schema)

            # Single-writer mode: run sync inline (sharing self._writes across
            # concurrent asyncio tasks isn't safe — SQLAlchemy AsyncSession is
            # task-bound). Legacy mode: fire-and-forget bg task on a fresh
            # session (each bg task opens its own fresh session via the
            # _writes_session() fallback path).
            if self._use_single_write_session():
                await self._save_context_snapshot_background(
                    kind="initial",
                    context_view_json=context_view_data,
                    prompt_text=prompt_text,
                )
            else:
                asyncio.create_task(self._save_context_snapshot_background(
                    kind="initial",
                    context_view_json=context_view_data,
                    prompt_text=prompt_text,
                ))
            
            # Use cached schemas from prime_static() - no duplicate build.
            # When the report has many agents, render full schema only for the
            # focused subset and a thin roster of all agents (agents_roster);
            # otherwise render everything as before (agents_roster is None).
            schemas_ctx = view.static.schemas
            schemas_excerpt, agents_roster = await self._render_schemas_with_roster(schemas_ctx)
            self._rendered_focus_key = self._current_focus_key()
            # Agents whose schema the model already has: the run-start block,
            # then whatever _append_loaded_agents adds mid-run.
            self._schema_rendered_ids = _rendered_agent_ids(schemas_excerpt)
            _mlog(f"schemas_rendered len={len(schemas_excerpt)} roster={'y' if agents_roster else 'n'}")

            # Use cached resources from prime_static() - no duplicate build
            resources_ctx = view.static.resources
            try:
                resources_combined = resources_ctx.render_combined(top_k_per_repo=self.top_k_metadata_resources, index_limit=INDEX_LIMIT) if resources_ctx else ""
            except Exception:
                resources_combined = resources_ctx.render() if resources_ctx else ""
            _mlog(f"resources_rendered len={len(resources_combined)}")

            # History summary based on observation context only
            history_summary = self.context_hub.get_history_summary(self.context_hub.observation_builder.to_dict())

            # Compute previous tool call before this user message (DB-based, robust)
            prev_tool_name_before_last_user = None
            try:
                report_id = str(self.report_id) if self.report else None
                completion_created_at = getattr(self.system_completion, "created_at", None)
                if report_id:
                    stmt = (
                        select(ToolExecution.tool_name, ToolExecution.started_at)
                        .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
                        # Through the completion, so a rewound turn's tools
                        # (hidden with their completion) do not count.
                        .join(Completion, Completion.id == AgentExecution.completion_id)
                        .where(AgentExecution.report_id == report_id)
                    )
                    if completion_created_at is not None:
                        # Only consider tool executions strictly before this system completion
                        stmt = stmt.where(
                            (ToolExecution.started_at == None) | (ToolExecution.started_at < completion_created_at)
                        )
                    stmt = stmt.order_by(ToolExecution.started_at.desc()).limit(1)
                    res = await self.db.execute(stmt)
                    row = res.first()
                    if row is not None:
                        prev_tool_name_before_last_user = row[0]
            except Exception:
                prev_tool_name_before_last_user = None

            # Use cached instructions from prime_static() - no duplicate build.
            # The planner can call read_instruction/search_instructions, so it
            # also gets the <available_instructions> catalog.
            inst_section = view.static.instructions
            instructions = inst_section.render(include_catalog=True) if inst_section else ""

            observation: Optional[dict] = None
            active_artifact = await self._get_active_artifact()
            # Org-configurable planner loop cap (`agent_max_steps`), clamped so a
            # bad stored value can't disable the loop or make it unbounded.
            try:
                _steps_cfg = self.organization_settings.get_config("agent_max_steps") if self.organization_settings else None
                step_limit = int(getattr(_steps_cfg, "value", 100) or 100)
            except (TypeError, ValueError):
                step_limit = 100
            step_limit = max(1, min(500, step_limit))
            if self._is_sub_agent and self._sub_agent:
                step_limit = max(3, min(step_limit, int(self._sub_agent.get("max_steps") or step_limit)))

            current_plan_decision = None
            invalid_retry_count = 0
            max_invalid_retries = 2
            
            # Track exact failed approaches (tool + hashed arguments) only
            # across adjacent planner rounds. Exhaustion asks the planner to
            # change strategy; it never completes the whole run.
            approach_failures = ApproachFailureTracker(threshold=3)

            # Rejected end_turn attempts while a current-run Plan still has
            # unchecked items. This has its own small liveness bound; the
            # global step limit must never be the checklist escape hatch.
            completion_review_count = 0
            
            # Circuit breaker for repeated successful actions (infinite success loop)
            # Training mode needs more headroom — iterative create_data calls are expected
            successful_tool_actions = []
            max_repeated_successes = 10 if self.mode == "training" else 2
            # Refuses a call whose result the planner already has (equivalent
            # arguments, the same produced query, or an A-B-A-B ping-pong) before
            # it runs, and ends the turn if the model keeps at it. The breaker
            # above only sees consecutive identical calls after they ran.
            loop_guard = LoopGuard(
                block_at=max(REPEAT_BLOCK_AT, max_repeated_successes + 1),
                is_sub_agent=bool(self._is_sub_agent),
            )

            # Cost cap on artifact generations per turn (each create/edit is a
            # full LLM code generation + validation renders). This is the ONLY
            # artifact-specific guard: the old consecutive-same-tool breaker
            # force-ended the turn after two edits with a canned success
            # message, but two different edits in one turn is a normal,
            # convergent plan (apply the change, then fix what validation
            # surfaced) — and identical-args loop detection can't apply here
            # because edit prompts are free text that never repeats verbatim.
            # Over-budget calls are refused (see the pre-execution check) with
            # a nudge→stop escalation modelled on repeated_call_action: the
            # FIRST refusal is a plain observation so the planner can close the
            # turn in its own words, but a planner that keeps re-requesting the
            # refused tool is ended on the next refusal. Sandbox testing showed
            # a purely non-terminal refusal makes a small model re-issue
            # edit_artifact ~24 times until the step limit and then narrate the
            # refused edit as if it had succeeded — so the escalation is what
            # keeps the turn both honest and bounded.
            from app.ai.agents.planner.artifact_refinement import ArtifactRefinementBudget
            artifact_refinement_budget = ArtifactRefinementBudget()
            verification_state = {"active": False, "artifact_id": None, "calls": 0, "repairs": 0,
                                  "group_id": f"verification:{self.current_execution.id}"}
            total_artifact_calls = 0
            max_total_artifact_calls = 4
            # Consecutive failed builds this turn (see ARTIFACT_BUILD_STOP_AT).
            artifact_build_failures: Dict[str, int] = {"n": 0}
            artifact_refusals = {"n": 0}
            # Last artifact version this turn actually saved, so a budget
            # refusal can report the real state rather than a bare failure.
            last_artifact_state: Dict[str, Any] = {}
            
            # Track whether completion.finished has been emitted to avoid duplicates
            completion_finished_emitted = False
            # Track whether the completion terminated in an error (e.g. an LLM
            # call failure that exhausted retries). The post-analysis tasks run
            # on this path too, so we use this to suppress follow-up suggestions
            # for a turn that ended on an error.
            completion_errored = False
            # Set when the outer loop burns through every allotted step without
            # a terminal break. That is a failed turn — the run produced no
            # final answer — and must never inherit the default 'success'.
            planner_steps_exhausted = False
            
            # Lazy draft build: don't pre-seed. The first create_instruction
            # or edit_instruction tool call lazy-creates the draft and writes
            # the id back into runtime_ctx; we capture it after each tool call
            # below. This avoids accumulating empty drafts when a training
            # session runs but doesn't actually edit anything.

            # Early scoring will be launched as a background task using an isolated session
            await self._apply_tool_permission_filter()
            await self._apply_email_availability_filter()
            await self._apply_agent_sandbox_filter()
            # Add native MCP tools AFTER the permission/availability filters so
            # they are never stripped by a filter that doesn't know about them,
            # and before routing/fallback so the catalog is final by loop start.
            await self._register_native_mcp_tools()
            # Rarely used built-ins leave the native tool list (search_tools +
            # call_tool reach them). After MCP registration, which owns the
            # gateway tools, so the two never disagree about them.
            await self._init_conditional_tools()
            self._apply_builtin_tool_deferral()
            # The schema block was rendered above, before registration knew
            # which MCP tools the run can call. Render it again when that
            # changed <mcp_tools> (once, before the first planner call).
            if getattr(self, "_mcp_context_changed", False):
                try:
                    schemas_excerpt, agents_roster = await self._render_schemas_with_roster(schemas_ctx)
                except Exception:
                    logger.debug("[agent] schema re-render after MCP registration failed", exc_info=True)
            # Agent Lists: one native submit_<list> tool per list on the report's
            # agents. Registered once, after MCP tools, so the tools block (the
            # first prompt-cache breakpoint) is stable for the whole run.
            await self._register_list_tools()
            try:
                remapped = nativize_replayed_calls(
                    self.transcript.turns,
                    getattr(self, "_list_tool_routing", None),
                    getattr(self, "_native_mcp_routing", None),
                    native_names=getattr(self, "_native_mcp_names", None),
                )
                if remapped:
                    logger.info("[transcript] replaying %d rehydrated gateway call(s) under their native names", remapped)
            except Exception:
                logger.exception("native replay remap failed")
            await self._setup_model_routing()
            # After the tool catalog is final: the saved-query decision issues a
            # describe_entity call only when the planner could have made it.
            await self._run_prehook_saved_query(prompt_text)
            await self._setup_delegate_models()
            await self._setup_llm_fallback()

            # What the provider answered when the last planner call failed.
            last_llm_error = ""
            # Loop-level rescue budget: how many unexpected iteration crashes
            # this run may absorb (retrying from the latest persisted context)
            # before escalating to the LLM fallback chain / failing the run.
            loop_error_retry_count = 0
            try:
                _lr_cfg = self.organization_settings.get_config("agent_loop_retries") if self.organization_settings else None
                max_loop_retries = int(getattr(_lr_cfg, "value", 2))
            except (TypeError, ValueError):
                max_loop_retries = 2
            max_loop_retries = max(0, min(10, max_loop_retries))
            _mlog(f"loop_starting step_limit={step_limit}")

            for loop_index in range(step_limit):

                # Sub-agent token cap: the step that hit it was told to finish; a

                # further step means it did not, so stop as step exhaustion does.

                if (

                    self._is_sub_agent and not self._sub_agent_finished

                    and self._sub_agent_tokens_exhausted_at is not None

                    and loop_index > self._sub_agent_tokens_exhausted_at + 1

                ):

                    planner_steps_exhausted = True

                    self._planner_steps_exhausted = True

                    self._sub_agent_tokens_exhausted = True

                    completion_errored = True

                    logger.warning("[agent] sub-agent token cap reached (%s tokens); stopping", self._sub_agent_tokens_used)

                    break
                self._iteration_count += 1
                try:
                    # Test-only fault injection (inert unless BOW_AGENT_LOOP_FAULTS is set):
                    # raises here so the rescue path below is exercisable end-to-end.
                    _maybe_inject_loop_fault(loop_index)
                    if self.sigkill_event.is_set():
                        break

                    # The previous step's calls + results become one turn pair
                    # on the transcript. Done here, at the top of the next
                    # iteration, because that is the point at which the batch
                    # is known to be complete.
                    _step_note = getattr(self, '_last_assistant_text', '') or ''
                    _step_reasoning = getattr(self, '_last_reasoning', '') or ''
                    self._flush_transcript_batch(
                        assistant_text=_step_note or None, reasoning=_step_reasoning or None,
                    )
                    self._last_assistant_text = ''
                    self._last_reasoning = ''

                    # Decisions set to run before every step (app.ai.prehook):
                    # after the previous step's results are on the transcript,
                    # before this step's context is built from it.
                    # (The first step's were asked before the loop, with the turn's.)
                    _custom = (await self._start_custom_decisions(loop_index, prompt_text, _step_note)
                               if loop_index > 0 else None)
                    await self._run_prestep_decisions(loop_index, prompt_text, _step_note, _step_reasoning)
                    await self._finish_custom_decisions(_custom, loop_index)

                    # Pick up any steering messages sent while the previous step ran
                    # — they flow into this iteration's planner input via
                    # _effective_user_message().
                    _new_steers = []
                    try:
                        # This iteration is the first to plan with them.
                        _new_steers = await self._collect_steering_messages(applies_to_loop_index=loop_index)
                    except Exception:
                        pass

                    # Release the pooled DB connection before this iteration's long
                    # planner LLM call + tool execution so concurrent completions
                    # don't starve the connection pool (idle-in-transaction).
                    await self._release_db_between_steps()

                    # The browser-tool policy check (own session, several permission
                    # queries) doesn't depend on the warm refresh: start it now so it
                    # overlaps; the planner-input build below awaits it where it used
                    # to run it.
                    _browser_catalog_task = asyncio.create_task(self._refresh_browser_tool_catalog())
                    _browser_catalog_task.add_done_callback(
                        lambda t: t.cancelled() or t.exception()  # mark retrieved if never awaited
                    )

                    # Refresh warm context (skip on first loop - already done above). When the last
                    # iteration ended with a post-tool refresh, only the in-memory transcript flush,
                    # the steering poll and a commit ran since; reuse that view unless a steer arrived.
                    if loop_index > 0:
                        _carried = getattr(self, "_carried_warm_view", None)
                        self._carried_warm_view = None
                        if _carried is not None and not _new_steers:
                            view = _carried
                        else:
                            view = await self._refresh_warm_traced("loop_start", loop_index=loop_index)
                            await self._update_context_token_metadata(view)
                
                    # Save pre-tool context snapshot in background (skip first loop - initial snapshot already saved)
                    if loop_index > 0:
                        pre_tool_view_data = self._build_slim_context_snapshot(view, top_k_schema=self.top_k_schema)
                        if self._use_single_write_session():
                            await self._save_context_snapshot_background(
                                kind="pre_tool",
                                context_view_json=pre_tool_view_data,
                            )
                        else:
                            asyncio.create_task(self._save_context_snapshot_background(
                                kind="pre_tool",
                                context_view_json=pre_tool_view_data,
                            ))

                    # Build enhanced planner input with validation and retry on failure
                    try:
                        # refresh_warm() just rebuilt messages for this loop. Reuse
                        # that section instead of issuing the same history queries
                        # a second time; keep a fail-open fallback for partial views.
                        messages_section = view.warm.messages
                        if messages_section is None:
                            messages_section = await self.context_hub.message_builder.build(max_messages=DEFAULT_CONTEXT_LIMITS["messages_max"])
                        messages_context = messages_section.render() if messages_section else ""
                        # Earlier user messages, newest first: the reply-language
                        # fallback when this turn's ask is too short to show one.
                        recent_user_messages = [
                            item.text for item in reversed(getattr(messages_section, "items", None) or [])
                            if getattr(item, "role", None) == "user" and item.text
                        ][:5]
                        # Use cached resources from prime_static() - static, no need to rebuild
                        resources_section = view.static.resources
                        resources_context = resources_section.render() if resources_section else ""
                        # Smaller combined excerpt to control tokens per-iteration
                        try:
                            resources_combined_small = resources_section.render_combined(top_k_per_repo=10, index_limit=200) if resources_section else ""
                        except Exception:
                            resources_combined_small = resources_context
                        # Files context (uploaded files schemas/metadata) - use cached
                        files_context = view.static.files.render() if getattr(view.static, "files", None) else ""
                        # Mentions context (current user turn mentions)
                        mentions_context = (view.warm.mentions.render() if getattr(view.warm, "mentions", None) else "")
                        # Entities context (catalog entities relevant to this turn)
                        entities_context = (view.warm.entities.render() if getattr(view.warm, "entities", None) else "")
                        # Active scheduled tasks for this report (for dedupe + cancellation)
                        scheduled_tasks_context = (view.warm.scheduled_tasks.render() if getattr(view.warm, "scheduled_tasks", None) else "")
                        watches_context = (view.warm.watches.render() if getattr(view.warm, "watches", None) else "")
                        broadcasts_context = (view.warm.broadcasts.render() if getattr(view.warm, "broadcasts", None) else "")
                        app_activity_context = (view.warm.app_activity.render() if getattr(view.warm, "app_activity", None) else "")
                        # Loadable prior steps (so the planner prefers reuse via load_step)
                        available_steps_context = await self._build_available_steps_context()

                        # User-uploaded images, resolved once per run and kept
                        # attached on EVERY iteration. Attaching them only on
                        # loop 0 meant the picture the user was asking about
                        # vanished as soon as the agent took its first step,
                        # and the only way back was to spend another step
                        # reading it with read_file.
                        if self._user_images_cache is None:
                            self._user_images_cache = await self._load_images_as_input()
                        user_images = list(self._user_images_cache)

                        # Tool-supplied images (rendered pages, screenshots),
                        # newest _MAX_RETAINED_IMAGES retained.
                        observation_images = self._collect_vision_images(observation, loop_index)

                        # Combine user images + observation images
                        all_images = user_images + observation_images
                        user_name, user_note, user_memory, user_profile_attributes = await self._resolve_user_profile()
                        # Mid-run focus change (set_report_agents): re-render the
                        # schema block + roster so the NEXT planner turn actually
                        # carries the newly focused agents' schema. The initial
                        # render happens once before the loop; this only re-runs
                        # when report.focused_data_source_ids changed since then.
                        _focus_key = self._current_focus_key()
                        if _focus_key != getattr(self, "_rendered_focus_key", _focus_key):
                            await self._ensure_clients_for_attached()
                            # An agent that joined the working set brings its
                            # MCP tools; the schema render below then lists
                            # them under <mcp_tools> from the new catalog.
                            await self._refresh_native_mcp_tools()
                            _appended = await self._append_loaded_agents(schemas_ctx, instructions)
                            if _appended is None:
                                schemas_excerpt, agents_roster = await self._render_schemas_with_roster(schemas_ctx)
                                self._schema_rendered_ids = _rendered_agent_ids(schemas_excerpt)
                            # Re-scope the standing <instructions> block too: it was
                            # built at run start for the initial agents, so a mid-run
                            # added agent's always-on rules would otherwise be
                            # invisible (the model then chases them via repeated
                            # describe_tables calls).
                            try:
                                from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder
                                # Scope to the roster's focus (now including any
                                # agent focused/loaded this run), so a mid-run
                                # added agent's always-on rules become visible
                                # while other agents' rules stay deferred.
                                _instr_scope = self._resolve_instruction_scope_ids()
                                _ib = InstructionContextBuilder(
                                    self.db, self.organization,
                                    current_user=getattr(self.head_completion, "user", None) if self.head_completion else None,
                                    organization_settings=self.organization_settings,
                                    data_source_ids=_instr_scope,
                                    folder_id=report_folder_ids(self.report),
                                    mode=self._instruction_mode,
                                    channel=getattr(self.context_hub, "instruction_channel", None),
                                    application_id=getattr(self.context_hub, "application_id", None),
                                    platform_id=getattr(self.context_hub, "instruction_platform_id", None),
                                )
                                # On demand: reuse the run-start query so the
                                # catalog keeps its match ordering. Off: the
                                # previous query-less rebuild, unchanged.
                                _on_demand = getattr(self.context_hub, "smart_on_demand", False)
                                if _appended is None:
                                    # Re-render path only: on the append path the
                                    # new agents' always-on rules rode in with their
                                    # schema, and the standing block stays
                                    # byte-stable (prompt cache).
                                    instructions = (await _ib.build(
                                        query=getattr(self.context_hub, "last_instruction_query", None) if _on_demand else None,
                                    )).render(include_catalog=True)
                                # Also re-scope the shared hub builder: create_data
                                # builds its viz-instruction slice through it per
                                # call, so without this a mid-run added agent's
                                # rules never reach the coder either.
                                if getattr(self.context_hub, "instruction_builder", None) is not None and self.report:
                                    self.context_hub.instruction_builder.data_source_ids = _instr_scope
                            except Exception:
                                logger.exception("instruction re-scope on focus change failed")
                            self._rendered_focus_key = _focus_key
                            _mlog(f"schemas_{'appended' if _appended is not None else 'rerendered'} "
                                  f"len={len(_appended) if _appended is not None else len(schemas_excerpt)} focus={_focus_key}")
                        await _browser_catalog_task
                        # An agent attached mid-run (create_agent,
                        # set_report_agents) brings its file / mail / note
                        # tools into this step's catalog.
                        try:
                            # Project files load async, so the catalog built in
                            # __init__ can't see them; load them before the
                            # refresh so read_file / grep_files get offered.
                            await self._get_project_files()
                            self._refresh_capability_tools()
                        except Exception:
                            logger.exception("capability tool refresh failed")
                        try:
                            # edit_artifact after create_artifact, read_query
                            # after create_data... (deferred_tools.CONDITIONAL).
                            await self._refresh_conditional_tools()
                        except Exception:
                            logger.exception("conditional tool refresh failed")
                        planner_input = PlannerInput(
                            organization_name=self.organization.name,
                            artifact_brand=self._planner_brand_note(),
                            organization_ai_analyst_name=self.ai_analyst_name,
                            timezone=self.org_timezone,
                            locale=self.org_locale,
                            week_start=self.org_week_start,
                            instructions=instructions,
                            user_message=self._effective_user_message(),
                            response_locale=getattr(self, "response_locale", None),
                            steering_context=self._render_steering_context(),
                            decision_checks_context=self._render_decision_checks(),
                            schemas_excerpt=None,
                            schemas_combined=schemas_excerpt,
                            agents_roster=agents_roster,
                            schemas_names_index=None,
                            files_context=files_context,
                            mentions_context=mentions_context,
                            entities_context=entities_context,
                            available_steps_context=available_steps_context,
                            scheduled_tasks_context=scheduled_tasks_context,
                            watches_context=watches_context or None,
                            secrets_context=(await self._get_run_secrets()).render_block() or None,
                            broadcasts_context=broadcasts_context or None,
                            app_activity_context=app_activity_context or None,
                            history_summary=history_summary,
                            messages_context=messages_context,
                            recent_user_messages=recent_user_messages or None,
                            resources_context=resources_context,
                            resources_combined=(resources_combined_small if 'resources_combined' not in locals() else resources_combined),
                            last_observation=observation,
                            past_observations=self.context_hub.observation_builder.tool_observations,
                            transcript=self.transcript,
                            provider_name=getattr(getattr(self.model, "provider", None), "provider_type", None),
                            context_window_tokens=getattr(self.model, "context_window_tokens", None),
                            max_images_per_request=_agent_image_limit(self),
                            context_profile=self._prompt_context_profile(),
                            authoring_guide_loaded=bool(getattr(self, "_authoring_guide_shown", False)),
                            external_platform=self.platform,
                            tool_catalog=self.planner.tool_catalog,
                            forced_tools=self._forced_tools_next,
                            mode=self.mode,
                            platform_context=self.platform_context,
                            citations_enabled=not self._request_disables("citations"),
                            images=all_images if all_images else None,
                            active_artifact=active_artifact,
                            limit_row_count=int(self.organization_settings.get_config("limit_row_count").value) if self.organization_settings.get_config("limit_row_count") and self.organization_settings.get_config("limit_row_count").value else None,
                            allow_llm_see_data=bool(getattr(self.organization_settings.get_config("allow_llm_see_data"), "value", True)),
                            can_view_code=await self._code_visible_for_run(),
                            disabled_tools=sorted(self._disabled_tools),
                            mcp_tools_enabled=bool(getattr(self.organization_settings.get_config("enable_mcp_tools"), "value", False)) and "execute_mcp" not in self._disabled_tools,
                            web_fetch_enabled=bool(getattr(self.organization_settings.get_config("enable_web_fetch"), "value", False)) and "web_fetch" not in self._disabled_tools and "web_fetch" not in self._context_off_tools,
                            **self._sandbox_planner_flags(),
                            ml_training_enabled=ml_training_settings(self.organization_settings)[0],
                            notes_enabled=getattr(self, "_notes_enabled", False),
                            notes_context=(await build_notes_context(self.db, str(self.report_id)) if getattr(self, "_notes_enabled", False) and self.report else None),
                            project_context=(await self._build_project_context()),
                            monitoring_context=getattr(self, "_monitoring_hint", None),
                            model_training_enabled=self._model_training_enabled(),
                            training_runs_context=await self._training_runs_context(),
                            web_search_enabled=self._web_search_enabled(),
                            web_search_domains=self._web_search_domains(),
                            scheduled_context=await self._build_scheduled_context(),
                            user_name=user_name,
                            user_note=user_note,
                            user_memory=user_memory,
                            memory_hint=self._memory_hint(),
                            user_profile_attributes=user_profile_attributes,
                            # Org setting drives parallel emission end-to-end: cap > 1
                            # relaxes the one-tool-per-turn prompt rule and lifts the
                            # provider parallel_tool_calls restriction. The knowledge
                            # harness / title paths keep the default (False) — their
                            # simpler loops dispatch one tool at a time.
                            parallel_tools_enabled=self._tool_concurrency() > 1,
                            current_model=self._routing_prompt_state()[0],
                            routing_state=self._routing_prompt_state()[1],
                            routing_specialist=getattr(self._routing_controller, "specialist_ref", None),
                            model_id=self._planner_capability_model_id(),
                        )
                        await self._apply_sub_agent_planner_input(planner_input, loop_index=loop_index, step_limit=step_limit)
                        if self.sigkill_event.is_set():
                            break
                        planner_input.images = self._planner_images(
                            planner_input, user_images, observation_images
                        )
                        # Trim context if it exceeds the model's token budget. After a
                        # context_length rejection the run's shrink factor tightens the
                        # window (see _handle_context_overflow) so the retry provably
                        # sends fewer tokens instead of replaying the same overflow.
                        from app.ai.context.context_hub import trim_context_to_budget, DEFAULT_TOKEN_BUDGET
                        _ctx_window = getattr(self.model, "context_window_tokens", None) if self.model else None
                        _ctx_factor = getattr(self, "_context_budget_factor", 1.0)
                        if _ctx_factor < 1.0:
                            _ctx_window = max(4000, int((_ctx_window or DEFAULT_TOKEN_BUDGET) * _ctx_factor))
                            logger.info(
                                "[agent] trimming context to shrunk window %s (factor %.2f)",
                                _ctx_window, _ctx_factor,
                            )
                        # The context budget ladder: decay, fold, then the
                        # last-resort trim below — all against one budget.
                        await self._govern_context(planner_input, messages_section)
                        # The trim estimates only the variable fields; the
                        # anchor offset is the fixed prompt it cannot see
                        # (system prompt, tool catalog). Shrink its window by
                        # that much so it measures what the provider counts.
                        _trim_window = _ctx_window
                        if self._ctx_anchor.known and self._ctx_anchor.offset > 0:
                            _trim_window = max(
                                (_ctx_window or DEFAULT_TOKEN_BUDGET) - self._ctx_anchor.offset,
                                16_000,
                            )
                        trim_context_to_budget(
                            planner_input,
                            model_context_window=_trim_window,
                        )
                        # What we are about to send, by our estimate — paired
                        # with the provider's prompt_tokens to calibrate.
                        self._last_request_estimate = estimate_planner_input_tokens(planner_input)
                        # Kick off early scoring in background without blocking the loop (isolated DB session).
                        # Only on the first planner step: this scores the *initial* instructions/context
                        # effectiveness for the turn. It previously fired every iteration, doing N redundant
                        # Judge LLM calls + DB sessions that all overwrote the same completion.
                        if loop_index == 0:
                            asyncio.create_task(self._run_early_scoring_background(planner_input))
                    except ValidationError as ve:
                        if invalid_retry_count >= max_invalid_retries:
                            # Too many retries, exit loop
                            break
                        observation = {
                            "summary": "Planner input invalid; retrying",
                            "error": {"code": "input_validation_error", "message": str(ve)},
                        }
                        invalid_retry_count += 1
                        try:
                            seq = await self.project_manager.next_seq(self.db, self.current_execution)
                            await self._emit_sse_event(SSEEvent(
                                event="planner.retry",
                                completion_id=str(self.system_completion_id),
                                agent_execution_id=str(self.current_execution.id),
                                seq=seq,
                                data={
                                    "reason": "input_validation_error",
                                    "attempt": invalid_retry_count,
                                }
                            ))
                        except Exception:
                            pass
                        # Retry next loop iteration
                        continue

                    # PLAN: pre-create a skeleton planning block so tokens can stream immediately
                    analysis_done = False
                    current_block_id = None
                    token_accumulator = {"reasoning": "", "content": ""}
                    plan_streamer = None
                    # Stable sequence for the entire planner decision lifespan
                    decision_seq = None

                    # Pre-create a placeholder block — emit SSE immediately, persist DB in background.
                    pre_seq = await self.project_manager.next_seq(self.db, self.current_execution)
                    decision_seq = pre_seq
                    # Generate stable IDs in-memory so SSE fires without waiting for DB.
                    _pre_block_id = str(_uuid_mod.uuid4())

                    try:
                        await self._emit_sse_event(SSEEvent(
                            event="block.upsert",
                            completion_id=str(self.system_completion_id),
                            agent_execution_id=str(self.current_execution.id),
                            seq=pre_seq,
                            data={"block": {
                                "id": _pre_block_id,
                                "source_type": "decision",
                                "loop_index": loop_index,
                                "status": "in_progress",
                                "title": "Planning (action)",
                                "icon": "🧠",
                                "content": None,
                                "reasoning": None,
                                "plan_decision_id": None,
                                "tool_execution_id": None,
                                "started_at": None,
                                "completed_at": None,
                            }}
                        ))
                        current_block_id = _pre_block_id
                    except Exception as _emit_exc:
                        logger.warning(f"[agent] Failed to emit pre-create block.upsert: {_emit_exc!r}")
                        current_block_id = None

                    # Initialize throttled text streamer immediately with the in-memory block ID.
                    if current_block_id:
                        async def _next_seq():
                            return await self.project_manager.next_seq(self.db, self.current_execution)
                        async def _persist_partials(
                            reasoning: str,
                            content: str,
                            _bid=current_block_id,
                            _li=loop_index,
                            _bi=int(pre_seq * 100),
                        ):
                            await self._persist_planning_block_partial(
                                block_id=_bid,
                                loop_index=_li,
                                block_index=_bi,
                                reasoning=reasoning,
                                content=content,
                            )
                        plan_streamer = PlanningTextStreamer(
                            emit=self._emit_sse_event,
                            seq_fn=_next_seq,
                            completion_id=str(self.system_completion_id),
                            agent_execution_id=str(self.current_execution.id),
                            block_id=current_block_id,
                            persist=_persist_partials,
                        )
                    else:
                        plan_streamer = None

                    # Write-on-complete: no skeleton PlanDecision written here.
                    # The final PlanDecision + CompletionBlock are written once at planner.decision.final.

                    async def _cancel_skeleton_block(reason: str):
                        """Emit a cancelled block.upsert for the pre-created skeleton so the UI
                        doesn't leave an empty 'Planning (action)' card hanging when a retry or
                        interrupt path skips the decision.final persist."""
                        if not current_block_id:
                            return
                        try:
                            _c_seq = await self.project_manager.next_seq(
                                self.db, self.current_execution
                            )
                            await self._emit_sse_event(SSEEvent(
                                event="block.upsert",
                                completion_id=str(self.system_completion_id),
                                agent_execution_id=str(self.current_execution.id),
                                seq=_c_seq,
                                data={"block": {
                                    "id": current_block_id,
                                    "source_type": "decision",
                                    "loop_index": loop_index,
                                    "status": "cancelled",
                                    "title": "Planning (cancelled)",
                                    "icon": "🧠",
                                    "content": None,
                                    "reasoning": None,
                                    "plan_decision_id": None,
                                    "tool_execution_id": None,
                                    "started_at": None,
                                    "completed_at": None,
                                    "cancel_reason": reason,
                                }}
                            ))
                        except Exception as _cexc:
                            logger.debug(f"[agent] cancel_skeleton emit failed: {_cexc!r}")
                        # Remove the persisted partial-text skeleton (if the
                        # snapshot cadence wrote one) so a reload doesn't show a
                        # stale in-progress planning card for a cancelled attempt.
                        try:
                            from app.models.completion_block import CompletionBlock as _CB
                            _skel = await self.db.get(_CB, current_block_id)
                            if _skel is not None and _skel.plan_decision_id is None and _skel.source_type == 'decision':
                                await self.db.delete(_skel)
                                await self.db.commit()
                        except Exception:
                            logger.warning("[agent] removing a cancelled planning block failed; rolling back", exc_info=True)
                            try:
                                await self.db.rollback()
                            except Exception:
                                pass

                    _ws_block_count = 0  # native web-search tool blocks emitted this turn
                    _ws_tool_execs = []  # (tool_execution, block) per web search, for citation backfill
                    async for evt in self._iter_planner_events_with_span(planner_input, loop_index):
                        if self.sigkill_event.is_set():
                            await _cancel_skeleton_block("sigkill")
                            break

                        # Hard steer: a steering message arrived while this decision
                        # was streaming. Abort it and re-plan immediately with the
                        # steer in context (same contract as the retry flow below:
                        # set observation, break, outer loop continues).
                        if self._steering_interrupt.is_set():
                            self._steering_interrupt.clear()
                            # This decision is cancelled; the re-plan in the
                            # next iteration is the first step to act on them.
                            _steers = await self._collect_steering_messages(
                                applies_to_loop_index=loop_index + 1 if loop_index + 1 < step_limit else None
                            )
                            if _steers:
                                await _cancel_skeleton_block("steering")
                                observation = {
                                    "summary": (
                                        "INTERRUPTED: the user sent steering instructions while "
                                        "you were planning. See <steering_updates> and re-plan "
                                        "now incorporating them."
                                    ),
                                }
                                break

                        # Handle typed events
                        if evt.type == "planner.tokens":
                            # Do not forward raw JSON tokens; deltas will be emitted from decision partials
                            continue

                        elif evt.type == "planner.web_search":
                            # Native (provider-executed) web search finished during
                            # planning. Record it as a real tool execution + block so
                            # it renders like other tools (query in arguments_json).
                            try:
                                _q = evt.query or (", ".join(evt.queries) if evt.queries else "")
                                _queries = evt.queries or ([evt.query] if evt.query else [])
                                _te = await self.project_manager.start_tool_execution(
                                    self.db,
                                    agent_execution=self.current_execution,
                                    plan_decision_id=None,
                                    tool_name="web_search",
                                    tool_action="search",
                                    arguments_json={"query": _q, "queries": _queries},
                                    # This event is emitted only after the
                                    # provider search has completed. Persist it
                                    # atomically with the result below instead
                                    # of adding a redundant pre-result commit.
                                    persist_before_dispatch=False,
                                )
                                # The provider reports per-call status; treat anything
                                # other than 'completed' (e.g. 'failed', 'incomplete')
                                # as an error so it doesn't render as a silent success.
                                _ws_ok = (evt.status or "completed") == "completed"
                                _te = await self.project_manager.finish_tool_execution(
                                    self.db,
                                    tool_execution=_te,
                                    status="success" if _ws_ok else "error",
                                    success=_ws_ok,
                                    result_summary=(f"Searched: {_q}" if _q else "Web search") if _ws_ok else f"Web search {evt.status or 'failed'}",
                                    error_message=None if _ws_ok else f"web search {evt.status or 'failed'}",
                                    result_json={"query": _q, "queries": _queries, "status": evt.status},
                                )
                                # Order the searches just before the planning/answer
                                # block of this turn (which sits at decision_seq*100),
                                # in execution order (first search on top).
                                _base_seq = decision_seq if decision_seq is not None else 1
                                _ws_bi = int(_base_seq) * 100 - 50 + _ws_block_count
                                _ws_block_count += 1
                                _ws_block = await self.project_manager.insert_standalone_tool_block(
                                    self.db,
                                    completion=self.system_completion,
                                    agent_execution=self.current_execution,
                                    tool_execution=_te,
                                    loop_index=loop_index,
                                    title="Web search",
                                    icon="🔍",
                                    block_index=_ws_bi,
                                )
                                _ws_schema = await serialize_block_v2(self.db, _ws_block)
                                _ws_seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                await self._emit_sse_event(SSEEvent(
                                    event="block.upsert",
                                    completion_id=str(self.system_completion_id),
                                    agent_execution_id=str(self.current_execution.id),
                                    seq=_ws_seq,
                                    data={"block": _ws_schema.model_dump()},
                                ))
                                _ws_tool_execs.append((_te, _ws_block))
                            except Exception as _ws_exc:
                                logger.warning(f"[agent] web_search tool block failed: {_ws_exc!r}")
                            continue

                        elif evt.type == "planner.decision.partial":
                            decision = evt.data  # Already validated PlannerDecision from planner_v2

                            # Store latest decision in memory for final persist (NO DB writes during streaming)
                            current_plan_decision_data = decision

                            # Capture a stable sequence for the eventual persisted decision.
                            # Text streaming uses PlanningTextStreamer below; avoid assigning
                            # an SSE sequence for every text-only planner partial.
                            if decision_seq is None:
                                decision_seq = await self.project_manager.next_seq(self.db, self.current_execution)

                            # Emit incremental, throttled token deltas for reasoning/content.
                            # final_answer and assistant_message are mutually exclusive by prompt contract:
                            # - assistant_message: set only when analysis_complete=False (brief action status)
                            # - final_answer: set only when analysis_complete=True (detailed user response)
                            # Stream whichever is present — never mix them to avoid delta collision.
                            try:
                                new_reasoning = getattr(decision, "reasoning_message", None) or ""
                                new_content = getattr(decision, "final_answer", None) or getattr(decision, "assistant_message", None) or ""
                                if plan_streamer:
                                    await plan_streamer.update(new_reasoning, new_content, reset_on_source_change=True)
                                # Keep the latest narration for the transcript.
                                # Without it the assistant turn holds only tool
                                # calls, so the model cannot see what it told
                                # the user last step — observed live: asked to
                                # restate column names it had listed correctly
                                # two turns earlier, it invented a new list.
                                if new_content:
                                    self._last_assistant_text = new_content
                                if new_reasoning:
                                    self._last_reasoning = new_reasoning
                            except Exception:
                                pass

                            # Emit decision.partial only for action metadata. Text already
                            # streams through block.delta.token/block.delta.text; repeating
                            # cumulative reasoning/assistant/final_answer here can dominate
                            # SSE bandwidth for long answers.
                            action_present = decision.action is not None
                            if action_present:
                                action_payload = decision.action.model_dump()
                                # A submit_<list> call streams a record count
                                # (planner _progress); name the list so the
                                # card can say where it is writing.
                                route = (getattr(self, "_list_tool_routing", None) or {}).get(action_payload.get("name"))
                                if route and isinstance(action_payload.get("arguments"), dict):
                                    progress = dict(action_payload["arguments"].get("_progress") or {})
                                    progress["list_name"] = route.get("list_name")
                                    progress["list_id"] = route.get("list_id")
                                    progress["data_source_id"] = route.get("data_source_id")
                                    action_payload["arguments"] = {"_progress": progress}
                                event_seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                await self._emit_sse_event(SSEEvent(
                                    event="decision.partial",
                                    completion_id=str(self.system_completion_id),
                                    agent_execution_id=str(self.current_execution.id),
                                    seq=event_seq,
                                    data={
                                        "plan_type": decision.plan_type,
                                        "reasoning": None,
                                        "assistant": None,
                                        "final_answer": None,
                                        "action": action_payload,
                                    }
                                ))
                    
                        elif evt.type == "planner.decision.final":
                            decision = evt.data  # Already validated PlannerDecision from planner_v2
                            self._settle_forced(decision)
                            self._record_planner_token_metadata_from_decision(decision, view=view)
                            # Track whether analysis is complete
                            analysis_done = bool(getattr(decision, "analysis_complete", False))

                            # ``end_turn`` is a request to finish, not proof
                            # that a multi-step task is done. A current-run
                            # Plan note with pending items forces another
                            # planner iteration before anything is persisted as
                            # a successful final decision.
                            _gate_actions = list(getattr(decision, "actions", None) or [])
                            if not _gate_actions and getattr(decision, "action", None) is not None:
                                _gate_actions = [decision.action]
                            if (
                                analysis_done
                                and not _gate_actions
                                and getattr(self, "_notes_enabled", False)
                                and self.current_execution is not None
                            ):
                                _checklist = await load_run_completion_checklist(
                                    self.db,
                                    execution_id=str(self.current_execution.id),
                                )
                                _completion_gate = evaluate_completion_gate(
                                    _checklist,
                                    plan_required=False,
                                )
                                if should_reject_completion(
                                    _completion_gate,
                                    prior_rejections=completion_review_count,
                                ):
                                    completion_review_count += 1
                                    analysis_done = False
                                    decision.analysis_complete = False
                                    # Do not replay the provisional final answer
                                    # as accepted assistant transcript context.
                                    self._last_assistant_text = ""
                                    observation = {
                                        "summary": (
                                            "Completion was not accepted because the current Plan "
                                            "note still has unchecked required items."
                                        ),
                                        "completion_review": {
                                            "status": "incomplete",
                                            "reason": _completion_gate.reason,
                                            "attempt": completion_review_count,
                                            "unchecked_items": list(_checklist.pending_items),
                                        },
                                        "instruction": (
                                            "Continue the task. Complete the pending work and use "
                                            "edit_note to check off each item only when supported by "
                                            "the evidence already gathered."
                                        ),
                                    }
                                    # Keep rejected completion candidates in the
                                    # DB even though their UI skeleton is
                                    # cancelled. Without this, repeated reviews
                                    # disappear and a 100-step loop looks like a
                                    # handful of ordinary actions over SSH.
                                    try:
                                        if decision_seq is None:
                                            decision_seq = await self.project_manager.next_seq(
                                                self.db, self.current_execution
                                            )
                                        await self.project_manager.save_plan_decision_from_model(
                                            self.db,
                                            agent_execution=self.current_execution,
                                            seq=decision_seq,
                                            loop_index=loop_index,
                                            planner_decision_model=decision,
                                            phase="completion_review",
                                        )
                                    except Exception as _review_persist_exc:
                                        logger.warning(
                                            "[agent] completion review persistence failed "
                                            "(loop=%s): %r",
                                            loop_index,
                                            _review_persist_exc,
                                        )
                                    await _cancel_skeleton_block("unfinished_plan_checklist")
                                    break
                                if not _completion_gate.accepted:
                                    logger.warning(
                                        "[agent] accepting completion after %d checklist "
                                        "rejections to preserve run liveness "
                                        "(execution=%s, pending=%d)",
                                        completion_review_count,
                                        getattr(self.current_execution, "id", None),
                                        len(_checklist.pending_items),
                                    )
                        
                            # Forced build: the user asked for a page or a document,
                            # nothing was built, and the turn is ending in text. A
                            # reminder did not change this (measured); instead the next
                            # planner call may only build or clarify, once per turn.
                            _build_kinds = set()
                            if (
                                analysis_done
                                and not _gate_actions
                                and not self._is_sub_agent
                                and self._forced_builds < 1
                                and total_artifact_calls == 0
                                and not (self._turn_tools & {"create_artifact", "edit_artifact", "create_doc", "edit_doc", "clarify"})
                            ):
                                _build_kinds = self._build_ask_kinds_for_turn()
                            _forced = self._forced_tools_for(_build_kinds) if _build_kinds else []
                            if _forced:
                                self._forced_builds += 1
                                self._forced_tools_next = _forced
                                analysis_done = False
                                decision.analysis_complete = False
                                self._last_assistant_text = ""
                                observation = {
                                    "summary": forced_build_note(_build_kinds),
                                    "error": {"code": "build_not_done", "message": "a build was asked for and none was done"},
                                }
                                try:
                                    if decision_seq is None:
                                        decision_seq = await self.project_manager.next_seq(
                                            self.db, self.current_execution
                                        )
                                    await self.project_manager.save_plan_decision_from_model(
                                        self.db,
                                        agent_execution=self.current_execution,
                                        seq=decision_seq,
                                        loop_index=loop_index,
                                        planner_decision_model=decision,
                                        phase="forced_build",
                                    )
                                except Exception as _forced_persist_exc:
                                    logger.warning(
                                        "[agent] forced build persistence failed (loop=%s): %r",
                                        loop_index,
                                        _forced_persist_exc,
                                    )
                                await _cancel_skeleton_block("build_not_done")
                                break

                            # Retry flow: invalid planner output OR underlying LLM error
                            if getattr(decision, "error", None):
                                err_code = getattr(decision.error, "code", "validation_error")
                                err_msg = getattr(decision.error, "message", "Invalid planner output")
                                # If the underlying error is an LLM call failure
                                # (auth/rate_limit/etc), surface a structured
                                # llm.error SSE so the UI can show a real toast
                                # instead of the user seeing a "completed" run
                                # with empty blocks.
                                llm_err_payload = None
                                if err_code == "stream_error":
                                    # Prefer the payload planner_v3 classified at
                                    # catch time, while the typed exception object
                                    # still existed — re-classifying str(exc) here
                                    # loses response metadata (botocore status,
                                    # SDK attrs) and misfires for providers whose
                                    # stringified errors carry no parsable status.
                                    _err_details = getattr(decision.error, "details", None)
                                    _pre_classified = (
                                        _err_details.get("llm_error")
                                        if isinstance(_err_details, dict) else None
                                    )
                                    if isinstance(_pre_classified, dict) and _pre_classified.get("code"):
                                        llm_err_payload = _pre_classified
                                    else:
                                        try:
                                            from app.ai.llm.errors import classify as _llm_classify
                                            _provider = getattr(getattr(self.model, "provider", None), "provider_type", None) or "unknown"
                                            _classified = _llm_classify(
                                                Exception(err_msg),
                                                provider=_provider,
                                                model=getattr(self.model, "model_id", None) if self.model else None,
                                            )
                                            llm_err_payload = _classified.to_dict()
                                        except Exception as _classify_exc:
                                            logger.warning(f"[agent] llm error classification failed: {_classify_exc!r}")

                                last_llm_error = ": ".join(filter(None, (
                                    (llm_err_payload or {}).get("summary"),
                                    (llm_err_payload or {}).get("provider_message"),
                                )))

                                # Context overflow: make the upcoming retry
                                # non-deterministic — shrink the trim budget and
                                # force a compaction pass — instead of replaying
                                # the exact prompt the provider just rejected.
                                # (context_length is not fallback-eligible here;
                                # the retry below runs against the same model.)
                                if llm_err_payload and llm_err_payload.get("code") == "context_length":
                                    try:
                                        await self._handle_context_overflow(llm_err_payload.get("provider_message"))
                                    except Exception:
                                        logger.warning("[agent] context overflow handling failed", exc_info=True)

                                # Output limit reached mid-reply (thinking shares
                                # max_tokens with the answer): the same request at
                                # the same effort ends the same way, so the retry
                                # below runs one level lower. Tools already run at
                                # tool_effort(), so only the planner changes.
                                # A classifier refusal behaves the same way: it
                                # repeated on every same-effort retry observed and
                                # did not occur one level lower.
                                if err_code in ("output_limit", "refusal"):
                                    _lowered = lower_effort(getattr(self, "_reasoning_effort", None))
                                    if _lowered:
                                        logger.warning(
                                            "[agent] planner step ended with %s at effort=%s; retrying at %s",
                                            err_code, getattr(self, "_reasoning_effort", None), _lowered,
                                        )
                                        self._reasoning_effort = _lowered
                                        self._thinking_config = _effort_to_thinking_config(
                                            _lowered, getattr(self.model, "model_id", None)
                                        )

                                # LLM fallback (EE): on an availability-class error,
                                # swap to the next candidate in the org's fallback
                                # order and re-run this planner turn on it, instead
                                # of burning retries against a failing model. When a
                                # swap happens we emit llm.fallback (informational)
                                # and skip the llm.error toast — the run continues.
                                if llm_err_payload and self._fallback_controller is not None:
                                    _fb_model = None
                                    try:
                                        _fb_model = self._fallback_controller.next_candidate(
                                            llm_err_payload.get("code", "")
                                        )
                                    except Exception:
                                        logger.warning("[fallback] candidate selection failed", exc_info=True)
                                    if _fb_model is not None:
                                        await self._persist_fallback_switch(_fb_model, llm_err_payload, loop_index)
                                        # Fresh retry budget on the new model; no
                                        # error observation — this is a clean redo.
                                        invalid_retry_count = 0
                                        observation = None
                                        await _cancel_skeleton_block("llm_fallback")
                                        break

                                if llm_err_payload:
                                    try:
                                        seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                        await self._emit_sse_event(SSEEvent(
                                            event="llm.error",
                                            completion_id=str(self.system_completion_id),
                                            agent_execution_id=str(self.current_execution.id),
                                            seq=seq,
                                            data={**llm_err_payload, "context": "planner", "attempt": invalid_retry_count + 1},
                                        ))
                                    except Exception:
                                        pass

                                # Deterministic rejections (a provider content
                                # filter) repeat on every re-run: fail the turn
                                # now, with the cause named, not after two more.
                                if _planner_retry_is_pointless(llm_err_payload):
                                    invalid_retry_count = max_invalid_retries

                                if invalid_retry_count >= max_invalid_retries:
                                    # Too many retries, treat as final error.
                                    # Also flip completion to error status with a
                                    # human-readable message so refresh shows it.
                                    analysis_done = True
                                    completion_errored = True
                                    await _cancel_skeleton_block("max_invalid_retries")
                                    # Mark completion_finished_emitted before the try so that even
                                    # if update_message fails, the success path at the end of the
                                    # outer loop is NOT taken (which would emit status='success').
                                    completion_finished_emitted = True
                                    if self.system_completion:
                                        try:
                                            # Compose a persisted message that preserves the actual
                                            # provider error text — never abstract-only. Prefer
                                            # `summary: provider_message` so refresh shows both
                                            # the friendly headline and what really came back.
                                            _summary = (llm_err_payload or {}).get("summary")
                                            _pmsg = (llm_err_payload or {}).get("provider_message")
                                            if _summary and _pmsg:
                                                _final_msg = f"{_summary}: {_pmsg}"
                                            else:
                                                _final_msg = _summary or _pmsg or err_msg or "Planner failed"
                                            await self._finish_rebuilds_before_error()
                                            await self.project_manager.update_completion_status(
                                                self.db, self.system_completion, 'error'
                                            )
                                            # Keep the classified failure on the completion so
                                            # unattended callers (scheduled tasks, triggers) can
                                            # say *why* it failed without re-deriving it from the
                                            # message text. update_message merges, so setting it
                                            # first preserves it.
                                            try:
                                                if isinstance(self.system_completion.completion, dict):
                                                    # No classified LLM payload → fall back to the
                                                    # planner's own typed error (e.g. empty_response
                                                    # with its stop reason + stream event mix) so the
                                                    # stored row stays diagnosable.
                                                    _planner_err_payload = llm_err_payload or {
                                                        "code": err_code,
                                                        "details": getattr(decision.error, "details", None),
                                                    }
                                                    self.system_completion.completion = {
                                                        **self.system_completion.completion,
                                                        "error": {**_planner_err_payload,
                                                                  "message": _final_msg},
                                                    }
                                            except Exception:
                                                pass
                                            await self.project_manager.update_message(
                                                self.db, self.system_completion, message=_final_msg
                                            )
                                            if self.event_queue:
                                                await self.event_queue.put(SSEEvent(
                                                    event="completion.finished",
                                                    completion_id=str(self.system_completion_id),
                                                    data={
                                                        "status": "error",
                                                        "error": {**(llm_err_payload or {"code": "validation_error", "summary": _final_msg, "provider_message": err_msg or ""}), "message": _final_msg},
                                                    },
                                                ))
                                        except Exception as _stop_exc:
                                            logger.warning(f"[agent] terminal-error completion update failed: {_stop_exc!r}")
                                            # Still emit completion.finished with error so the UI doesn't hang
                                            try:
                                                if self.event_queue:
                                                    await self.event_queue.put(SSEEvent(
                                                        event="completion.finished",
                                                        completion_id=str(self.system_completion_id) if self.system_completion else None,
                                                        data={
                                                            "status": "error",
                                                            "error": {**(llm_err_payload or {}), "message": err_msg or "Planner failed"},
                                                        },
                                                    ))
                                            except Exception:
                                                pass
                                    break
                                observation = {
                                    "summary": "Planner output invalid; retrying",
                                    "error": {
                                        "code": err_code,
                                        "message": err_msg,
                                    },
                                }
                                invalid_retry_count += 1
                                # Emit retry event
                                try:
                                    seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                    await self._emit_sse_event(SSEEvent(
                                        event="planner.retry",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=seq,
                                        data={
                                            "reason": "invalid_output",
                                            "attempt": invalid_retry_count,
                                        }
                                    ))
                                except Exception:
                                    pass
                                # Cancel the skeleton block so the UI doesn't keep an empty
                                # "Planning (action)" card from the previous attempt.
                                await _cancel_skeleton_block("validation_error")
                                # Stop streaming loop; outer loop will attempt again
                                break
                        
                            # Get next sequence number for SSE event ordering (in-memory, no DB)
                            event_seq = await self.project_manager.next_seq(self.db, self.current_execution)

                            if decision_seq is None:
                                decision_seq = event_seq

                            # Persist final PlanDecision (with timeout + retry).
                            # Wrapped in try/except so a DB failure doesn't block SSE.
                            try:
                                current_plan_decision = await self.project_manager.save_plan_decision_from_model(
                                    self.db,
                                    agent_execution=self.current_execution,
                                    seq=decision_seq,
                                    loop_index=loop_index,
                                    phase=("subagent" if self._is_sub_agent else None),
                                    planner_decision_model=decision,
                                    persist_tool_intents=True,
                                    max_tool_intents=self._max_actions_per_decision(),
                                )
                            except Exception as _pd_exc:
                                logger.error(
                                    f"[agent] save_plan_decision_from_model failed (loop={loop_index}): {_pd_exc!r}",
                                    exc_info=True,
                                )
                                current_plan_decision = None

                            # Emit decision.final FIRST — UI renders immediately, no DB wait.
                            await self._emit_sse_event(SSEEvent(
                                event="decision.final",
                                completion_id=str(self.system_completion_id),
                                agent_execution_id=str(self.current_execution.id),
                                seq=event_seq,
                                data={
                                    "analysis_complete": decision.analysis_complete,
                                    "final_answer": decision.final_answer,
                                    "metrics": decision.metrics.model_dump() if decision.metrics else None,
                                }
                            ))

                            # Finalize plan streamer (no DB needed).
                            try:
                                if plan_streamer:
                                    await plan_streamer.complete()
                            except Exception:
                                pass

                            # Upsert the CompletionBlock synchronously — tool execution needs it in DB.
                            # upsert_block_for_decision has a 5s timeout so it won't hang the stream.
                            # Only rebuild_completion_from_blocks goes to a background task.
                            if current_plan_decision is not None:
                                try:
                                    block = await self.project_manager.upsert_block_for_decision(
                                        self.db,
                                        self.system_completion,
                                        self.current_execution,
                                        current_plan_decision,
                                        preferred_id=_pre_block_id,  # Reuse the ID sent to the UI
                                    )
                                    current_block_id = str(block.id)
                                    # Emit updated block snapshot now that it's confirmed in DB.
                                    try:
                                        block_schema = await serialize_block_v2(self.db, block)
                                        _blk_seq = await self.project_manager.next_seq(
                                            self.db, self.current_execution
                                        )
                                        await self._emit_sse_event(SSEEvent(
                                            event="block.upsert",
                                            completion_id=str(self.system_completion_id),
                                            agent_execution_id=str(self.current_execution.id),
                                            seq=_blk_seq,
                                            data={"block": block_schema.model_dump()}
                                        ))
                                    except Exception as _blk_emit_exc:
                                        logger.warning(
                                            f"[agent] block.upsert emit failed: {_blk_emit_exc!r}"
                                        )
                                except Exception as _upsert_exc:
                                    logger.error(
                                        f"[agent] upsert_block_for_decision failed (loop={loop_index}): {_upsert_exc!r}",
                                        exc_info=True,
                                    )
                                    block = None

                                # Backfill web-search results: native web search only
                                # surfaces the cited sources at the END of the turn
                                # (annotations on the answer), so attach them to the
                                # last search record now that the turn is complete.
                                try:
                                    if _ws_tool_execs:
                                        _cites = getattr(decision, "web_search_citations", None) or []
                                        _last_te, _last_blk = _ws_tool_execs[-1]
                                        _last_te.result_json = {
                                            **(_last_te.result_json or {}),
                                            "sources": _cites,
                                        }
                                        _last_te.result_summary = (
                                            f"{len(_cites)} source(s) found" if _cites else "No results found"
                                        )
                                        self.db.add(_last_te)
                                        await self.db.commit()
                                        _bs = await serialize_block_v2(self.db, _last_blk)
                                        _bseq = await self.project_manager.next_seq(self.db, self.current_execution)
                                        await self._emit_sse_event(SSEEvent(
                                            event="block.upsert",
                                            completion_id=str(self.system_completion_id),
                                            agent_execution_id=str(self.current_execution.id),
                                            seq=_bseq,
                                            data={"block": _bs.model_dump()},
                                        ))
                                except Exception as _ws_cite_exc:
                                    logger.warning(f"[agent] web_search citation backfill failed: {_ws_cite_exc!r}")

                                # Rebuild transcript. Single-writer mode runs sync
                                # on self._writes; legacy mode schedules a bg task
                                # (coalesced with the post-tool rebuild below).
                                if not await self._rebuild_completion_sync_if_single_writer():
                                    self._request_rebuild_transcript()
                            else:
                                # plan_decision save failed — warn so it's observable.
                                try:
                                    _warn_seq = await self.project_manager.next_seq(
                                        self.db, self.current_execution
                                    )
                                    await self._emit_sse_event(SSEEvent(
                                        event="agent.warning",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=_warn_seq,
                                        data={"message": "Planning state could not be persisted; retrying may help"},
                                    ))
                                except Exception:
                                    pass
                        
                            # IMPORTANT: Check for action FIRST before checking analysis_complete.
                            # The LLM sometimes sets analysis_complete=true when it means "this is the
                            # final step" rather than "no action needed". If there's an action, execute it.
                            # Multi-tool: planner_v3 already collects all tool_use blocks emitted in
                            # one assistant message into decision.actions. Today we keep
                            # parallel_tool_calls=False / disable_parallel_tool_use=True at the
                            # provider level, so this list almost always has length 1 — but
                            # Bedrock and Gemini do not honor those flags, and Anthropic can
                            # occasionally violate them, so dispatch the full list correctly
                            # instead of dropping the tail. Order is preserved (model intent).
                            actions_list: list = list(getattr(decision, "actions", None) or [])
                            if not actions_list and decision.action is not None:
                                actions_list = [decision.action]
                            # Accept-cap: honor at most N tool calls from one decision.
                            # The tail is NOT silently dropped — it's reported back to
                            # the planner as not_executed so it can re-issue.
                            _dropped_actions: list = []
                            _max_actions = self._max_actions_per_decision()
                            if len(actions_list) > _max_actions:
                                _dropped_actions = actions_list[_max_actions:]
                                actions_list = actions_list[:_max_actions]
                                logger.warning(
                                    "[agent] decision emitted %d tool calls; capping at %d (%d deferred)",
                                    _max_actions + len(_dropped_actions), _max_actions, len(_dropped_actions),
                                )
                            # `action` keeps its name for back-compat with downstream branches
                            # below that haven't been moved into the dispatch path.
                            action = actions_list[0] if actions_list else None
                            _prestarted_tool_executions = {
                                int(te.action_index): te
                                for te in (
                                    getattr(current_plan_decision, "durable_tool_executions", [])
                                    if current_plan_decision is not None else []
                                )
                                if getattr(te, "action_index", None) is not None
                            }

                            # Only treat analysis_complete as terminal if there's NO action
                            if decision.analysis_complete and not action:
                                # Sub-agent: the record is the deliverable. A child that
                                # ends in prose without finish_subtask gets exactly one
                                # more iteration told to call it; the finalize step
                                # synthesises a partial record if it still does not.
                                if self._is_sub_agent and not self._sub_agent_finished and self._sub_agent_finish_nudges < 1:
                                    self._sub_agent_finish_nudges += 1
                                    observation = {
                                        "summary": (
                                            "You ended with text, but nothing was delivered: a sub-agent reports ONLY "
                                            "through finish_subtask. Call finish_subtask NOW with your record "
                                            "(outcome=partial or inconclusive if you are not sure; put what you "
                                            "found in summary/findings/evidence)."
                                        ),
                                        "error": {"code": "finish_subtask_required", "message": "finish_subtask not called"},
                                    }
                                    break
                                # Late steering: a steer may have arrived while this
                                # final plan streamed. Don't finalize over it — pick
                                # it up and give the planner another iteration.
                                try:
                                    # Not finalized: the next iteration re-plans with them.
                                    _late_steers = await self._collect_steering_messages(
                                        applies_to_loop_index=loop_index + 1 if loop_index + 1 < step_limit else None
                                    )
                                except Exception:
                                    _late_steers = []
                                if _late_steers:
                                    observation = {
                                        "summary": (
                                            "The user sent a steering update while you were "
                                            "finalizing. Re-plan and incorporate it before finishing."
                                        ),
                                    }
                                    break
                                # Final answer path (no tool to execute)
                                invalid_retry_count = 0

                                # The answer has streamed; its charts must be final before
                                # the run reports done (usually already landed meanwhile).
                                await self._settle_viz_refinements(wait=True, reason="final_answer")

                                # === IMMEDIATE: Emit completion.finished so UI updates instantly ===
                                # This unblocks thumbs up/debug icons and stop→submit button.
                                # We previously drained bg writes BEFORE emitting finished,
                                # adding ~2-3s of perceived latency for what is effectively
                                # transcript-rewrite + tool_executions FK persistence. The
                                # user-visible content has already streamed; finishing the
                                # SSE event sooner lets the UI flip out of "thinking" state
                                # immediately. The drain still happens — just in parallel
                                # with the rest of the SSE stream's tail (the trailing
                                # block.upsert from _bg_persist_tool lands a moment later).
                                if self.system_completion and not completion_finished_emitted:
                                    await self.project_manager.update_completion_status(
                                        self.db,
                                        self.system_completion,
                                        'success'
                                    )
                                    await self._emit_citations()
                                    if self.event_queue:
                                        await self.event_queue.put(SSEEvent(
                                            event="completion.finished",
                                            completion_id=str(self.system_completion_id),
                                            data={"status": "success"}
                                        ))
                                    completion_finished_emitted = True
                                    # Drain in the background so the queue stays open
                                    # until persist_tool/rebuild land, but we don't
                                    # block on them before signalling done.
                                    asyncio.create_task(
                                        self._drain_then_signal_answer(),
                                        name="agent.post_finished_drain",
                                    )

                                break
                            # Retry flow: non-terminal decision with no executable
                            # action. plan_type is deliberately NOT consulted here:
                            # a decision that reaches this point made no progress
                            # this iteration (nothing to run, nothing terminal), and
                            # decisions whose plan_type is None used to fall through
                            # a plan_type=="action" gate into a bare `continue` —
                            # replaying the identical prompt every step until the
                            # loop limit. Whatever the model or provider, a
                            # no-action non-terminal decision gets an explicit
                            # error observation and counts against the
                            # invalid-output budget; exhausting that budget ends
                            # the turn as an ERROR, never as an implicit success.
                            if not action:
                                if invalid_retry_count >= max_invalid_retries:
                                    analysis_done = True
                                    completion_errored = True
                                    completion_finished_emitted = True
                                    _np_err = {
                                        "code": "no_progress",
                                        "summary": "The model made no progress",
                                    }
                                    _np_msg = (
                                        "The model repeatedly returned neither a tool action nor an answer; "
                                        f"giving up after {invalid_retry_count + 1} attempts."
                                    )
                                    if self.system_completion:
                                        try:
                                            await self._finish_rebuilds_before_error()
                                            await self.project_manager.update_completion_status(
                                                self.db, self.system_completion, 'error'
                                            )
                                            try:
                                                if isinstance(self.system_completion.completion, dict):
                                                    self.system_completion.completion = {
                                                        **self.system_completion.completion,
                                                        "error": {**_np_err, "message": _np_msg},
                                                    }
                                            except Exception:
                                                pass
                                            await self.project_manager.update_message(
                                                self.db, self.system_completion, message=_np_msg
                                            )
                                            if self.event_queue:
                                                await self.event_queue.put(SSEEvent(
                                                    event="completion.finished",
                                                    completion_id=str(self.system_completion_id),
                                                    data={"status": "error",
                                                          "error": {**_np_err, "message": _np_msg}},
                                                ))
                                        except Exception as _np_exc:
                                            logger.warning(f"[agent] no-progress terminal update failed: {_np_exc!r}")
                                    break
                                observation = {
                                    "summary": "Planner returned neither a tool action nor a final answer; retrying",
                                    "error": {"code": "missing_action", "message": "Choose a tool and arguments, or finish with a clear final answer"},
                                }
                                invalid_retry_count += 1
                                # Emit retry event
                                try:
                                    seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                    await self._emit_sse_event(SSEEvent(
                                        event="planner.retry",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=seq,
                                        data={
                                            "reason": "missing_action",
                                            "attempt": invalid_retry_count,
                                        }
                                    ))
                                except Exception:
                                    pass
                                # End streaming loop so outer loop can retry
                                break

                            # === Multi-tool dispatch loop ===
                            # parallel_tool_calls=False / disable_parallel_tool_use=True keep
                            # actions_list at length 1 in the common case. The loop is here so
                            # that if a model violates the flag (Bedrock and Gemini do not
                            # honor it) every emitted tool runs with its own block + tool_execution
                            # row, instead of being silently dropped.
                            if not actions_list:
                                continue
                            _action_block_ids: list = [current_block_id]
                            # Pre-create extra blocks (one per additional action) so each
                            # action has a stable block id we can attach the tool_execution to.
                            for _ai in range(1, len(actions_list)):
                                try:
                                    _extra_block = await self.project_manager.upsert_block_for_decision(
                                        self.db, self.system_completion, self.current_execution,
                                        current_plan_decision, force_insert=True, tool_index=_ai,
                                    )
                                    _action_block_ids.append(str(_extra_block.id) if _extra_block else None)
                                    if _extra_block is not None:
                                        try:
                                            _eb_schema = await serialize_block_v2(self.db, _extra_block)
                                            _eb_seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                            await self._emit_sse_event(SSEEvent(
                                                event="block.upsert",
                                                completion_id=str(self.system_completion_id),
                                                agent_execution_id=str(self.current_execution.id),
                                                seq=_eb_seq,
                                                data={"block": _eb_schema.model_dump()},
                                            ))
                                        except Exception as _ebx:
                                            logger.warning(f"[agent] extra-block emit failed: {_ebx!r}")
                                except Exception as _eb_exc:
                                    logger.warning(f"[agent] extra-block upsert failed: {_eb_exc!r}")
                                    _action_block_ids.append(None)
                            # Tool executions of this batch that get a post-tool context
                            # snapshot, saved once after the batch (see below).
                            _post_snap_tool_exec_ids: list = []

                            async def _run_one(tool_index: int, action, _block_id_for_action, _inv, _view):
                                """Run ONE planner action end-to-end and return its outcome.

                                DB work (tool_execution row, context refresh, output handling,
                                persistence, SSE seq) runs under self._tool_db_lock — the shared
                                long-lived session is not safe for concurrent use and single-writer
                                mode funnels all writes through it by design. Only the tool's own
                                execution (LLM codegen + sandboxed code run) happens outside the
                                lock, which is where concurrent invocations actually overlap.

                                Loop-level aggregation (circuit breakers, analysis_complete,
                                planner observation, current_* adoption) happens AFTER the batch,
                                in action order — never in here.
                                """
                                tool_name = action.name
                                tool_input = action.arguments
                                tool_execution = _prestarted_tool_executions.get(tool_index)
                                # A miscased or wrapped name ("functions.create_data",
                                # "Create_Data<|channel|>…") that names exactly one
                                # offered tool runs as that tool. The action is renamed
                                # too, so the transcript replays the real name.
                                _repaired_name = self._repair_tool_name(tool_name)
                                if _repaired_name != tool_name:
                                    action.name = tool_name = _repaired_name

                                # A natively-registered MCP tool is rewritten into the
                                # equivalent execute_mcp call before anything else runs.
                                # Everything downstream — policy, identity forwarding,
                                # materialization, audit, and the persisted
                                # ToolExecution row — then behaves exactly as it does on
                                # the gateway path, so native registration changes how
                                # the model SEES the tool, not how we execute it.
                                tool_name, tool_input = self._rewrite_deferred_builtin_action(tool_name, tool_input)
                                tool_name, tool_input = self._rewrite_native_mcp_action(tool_name, tool_input)
                                tool_name, tool_input = self._rewrite_list_action(tool_name, tool_input)
                                # Server-owned grouping metadata never comes from model arguments.
                                tool_input = dict(tool_input or {})
                                tool_input.pop("_verification_group_id", None)
                                from app.ai.tools.implementations._browser_common import session_manager
                                _browser_session = session_manager.get(tool_input.get("session_id"), {
                                    "organization": self.organization, "user": getattr(self.head_completion, "user", None),
                                    "report": self.report, "agent_execution_id": str(self.current_execution.id),
                                    "sub_agent_id": self._sub_agent_id,
                                }) if tool_input.get("session_id") else None
                                _verifying = (tool_name == "browser_navigate" and bool(tool_input.get("artifact_id"))) or (
                                    tool_name.startswith("browser_") and _browser_session is not None and _browser_session.preview is not None)
                                _repairing = (verification_state["active"] and tool_name in {"edit_artifact", "read_artifact"}
                                              and tool_input.get("artifact_id") == verification_state["artifact_id"])
                                if _verifying:
                                    verification_state["active"] = True
                                    verification_state["artifact_id"] = tool_input.get("artifact_id") or _browser_session.preview.artifact["id"]
                                elif not _repairing:
                                    verification_state["active"] = False
                                if _verifying or _repairing:
                                    tool_input["_verification_group_id"] = verification_state["group_id"]
                                if tool_execution is not None:
                                    # Keep the durable row aligned with the actual
                                    # gateway call while retaining the provider's
                                    # own id/signature on the dedicated columns.
                                    tool_execution.tool_name = tool_name
                                    tool_execution.arguments_json = tool_input

                                async def _refuse_before_dispatch(_observation: dict, _success: bool = False):
                                    """Close a staged intent that policy/validation refused
                                    (or, with _success, one answered without running)."""
                                    if tool_execution is not None:
                                        async with self._tool_db_lock:
                                            self.project_manager._configure_finished_tool_execution(
                                                tool_execution,
                                                result_model=_observation,
                                                summary=_observation.get("summary", "Tool was not executed"),
                                                error_message=(
                                                    (_observation.get("error") or {}).get("message")
                                                    if isinstance(_observation.get("error"), dict)
                                                    else None
                                                ),
                                                success=_success,
                                                observation=_observation,
                                            )
                                            await self.project_manager.commit_tool_and_attach_block(
                                                self.db,
                                                self.system_completion,
                                                self.current_execution,
                                                tool_execution,
                                                block_id=_block_id_for_action,
                                            )
                                    return {
                                        "index": tool_index,
                                        "tool_name": tool_name,
                                        "tool_input": tool_input,
                                        "action": action,
                                        "skipped": True,
                                        "inv": _inv,
                                        "tool_execution": tool_execution,
                                        "observation": _observation,
                                    }

                                # A name the run does not have (a hallucinated or
                                # stale mcp__ name, typically one replayed from an
                                # earlier run's history) is an unknown tool, not a
                                # plan-type problem: say so and name what IS callable,
                                # so the model can recover on its next step.
                                if self.registry.get_metadata(tool_name) is None:
                                    return await _refuse_before_dispatch(self._unknown_tool_observation(tool_name))

                                # Validate tool availability for chosen plan_type
                                if not self._validate_tool_for_plan_type(tool_name, decision.plan_type):
                                    return await _refuse_before_dispatch({
                                            "summary": f"Tool '{tool_name}' not available for plan_type '{decision.plan_type}'",
                                            "error": {"code": "resolve_error", "message": "tool/plan_type mismatch"},
                                        })

                                tool = self.registry.get(tool_name)
                                if not tool:
                                    return await _refuse_before_dispatch({
                                            "summary": f"Tool '{tool_name}' unavailable",
                                            "error": {"code": "resolve_error", "message": "not registered"},
                                        })
                                # Backgroundable tools: wait_s is the agent's, not
                                # the tool's (docs/design/background-tool-execution.md).
                                # None = runs inside the turn as before.
                                _bg_wait_s = self._background_wait_for(tool, tool_input)
                                if self._is_sub_agent and self._sub_agent_allowed_tools is not None and tool_name not in self._sub_agent_allowed_tools:
                                    return await _refuse_before_dispatch({
                                            "summary": f"Tool '{tool_name}' is not available to a sub-agent; use the tools in your catalog and finish with finish_subtask.",
                                            "error": {"code": "resolve_error", "message": "outside sub-agent profile"},
                                        })
                                if tool_name == "execute_mcp" and not self._mcp_offered:
                                    # Every MCP call (native, call_tool, execute_mcp) is
                                    # execute_mcp by now: refused when the run offers none.
                                    return await _refuse_before_dispatch({
                                            "summary": "MCP tools are not available in this conversation; continue without them.",
                                            "error": {"code": "resolve_error", "message": "mcp tools not offered"},
                                        })
                                if tool_name in self._disabled_tools:
                                    return await _refuse_before_dispatch({
                                            "summary": f"Tool '{tool_name}' is switched off for this conversation; continue without it and say what you could not do.",
                                            "error": {"code": "resolve_error", "message": "switched off for this conversation"},
                                        })
                                if tool_name in self._context_off_tools:
                                    return await _refuse_before_dispatch({
                                            "summary": f"Tool '{tool_name}' is not available in this workspace; continue without it and say what you could not do.",
                                            "error": {"code": "resolve_error", "message": "not available in this workspace"},
                                        })


                                # A call equivalent to ones that already succeeded
                                # this turn is answered from what the planner has,
                                # not run again (see loop_guard).
                                _loop_refusal = loop_guard.check(tool_name, tool_input)
                                if _loop_refusal is not None:
                                    logger.warning("[agent] loop guard refused %s: %s", tool_name,
                                                   (_loop_refusal.get("error") or {}).get("code"))
                                    return await _refuse_before_dispatch(_loop_refusal)

                                # Artifact budget is enforced BEFORE execution: an
                                # over-budget call must not run (each one is a full
                                # artifact LLM generation). Refusals escalate like
                                # repeated_call_action: the FIRST is a plain
                                # observation so the planner can close the turn in
                                # its own words; if it re-requests an artifact tool
                                # anyway, the next refusal ends the turn with an
                                # honest, non-fabricated answer. Without the
                                # escalation a small model loops on the refusal to
                                # the step limit and then claims the refused edit
                                # succeeded.
                                if not artifact_refinement_budget.allow(tool_name, tool_input or {}):
                                    return await _refuse_before_dispatch({
                                        "summary": "The optional visual refinement was already used (it saved a version). Finish with the saved artifact; requested changes and functional repairs remain available.",
                                        "error": {"code": "visual_refinement_exhausted", "message": "One automatic visual refinement is allowed per request."},
                                    })

                                if tool_name in ("create_artifact", "edit_artifact") and total_artifact_calls >= max_total_artifact_calls:
                                    artifact_refusals["n"] += 1
                                    # Name the state that DID save. A refusal is a
                                    # deferral, not a broken artifact: without the
                                    # saved version in the message the planner
                                    # narrates the whole turn as a failure and the
                                    # user reads a working dashboard as broken.
                                    _saved_version = last_artifact_state.get("version")
                                    # An automatic browser check reported problems (or a
                                    # chat send that got no reply) and no later check
                                    # passed: the saved version is intact but NOT known
                                    # to work, so no text may claim it works.
                                    _problems = last_artifact_state.get("automatic_check_status") in (
                                        "problems_found", "not_verified")
                                    _saved_txt = (
                                        f"v{_saved_version} is saved and working with all {total_artifact_calls} "
                                        "of this turn's applied change(s)"
                                        if _saved_version is not None else
                                        f"all {total_artifact_calls} change(s) that ran this turn are saved"
                                    )
                                    if _problems:
                                        _saved_txt = (
                                            _saved_txt.replace(" is saved and working with ", " is saved with ")
                                            + ", but the last automatic check found problems that are not confirmed fixed"
                                        )
                                    _refusal_obs: Dict[str, Any] = {
                                        "summary": (
                                            (
                                                f"Artifact call budget reached ({max_total_artifact_calls} per turn); "
                                                f"'{tool_name}' was NOT executed and every further create/edit_artifact "
                                                f"call this turn will also be refused. {_saved_txt}. Only this one further "
                                                "change was deferred — it was not applied. Do NOT request artifact tools "
                                                "again. Write your final answer now: say what IS saved, say plainly that "
                                                "the problems the automatic check found are not confirmed fixed, "
                                                "then name the deferred change and tell the user to ask again to continue. "
                                                "Never describe a refused edit as completed."
                                            ) if _problems else (
                                                f"Artifact call budget reached ({max_total_artifact_calls} per turn); "
                                                f"'{tool_name}' was NOT executed and every further create/edit_artifact "
                                                f"call this turn will also be refused. NOTHING IS BROKEN: {_saved_txt}. "
                                                "Only this one further change was deferred — it was not applied. Do NOT "
                                                "request artifact tools again. Write your final answer now: lead with what "
                                                "IS done and saved, then name the single deferred change and tell the user "
                                                "to ask again to continue it. Never describe a refused edit as completed, "
                                                "and never describe the artifact as failed or broken — it is intact."
                                            )
                                        ),
                                        "error": {
                                            "code": "artifact_budget_exhausted",
                                            "message": (
                                                f"Edit limit for this turn reached ({max_total_artifact_calls} artifact "
                                                f"updates). This change was not applied and the dashboard is unchanged "
                                                f"— {_saved_txt}. Ask again to continue with the rest."
                                            ),
                                        },
                                        "artifact_deferred": True,
                                    }
                                    if _saved_version is not None:
                                        _refusal_obs["saved_version"] = _saved_version
                                    if artifact_refusals["n"] > 1:
                                        # The planner ignored the first refusal — end the
                                        # turn rather than let it loop to the step limit
                                        # (and then narrate the refused edit as done).
                                        _refusal_obs["analysis_complete"] = True
                                        _refusal_obs["final_answer"] = (
                                            f"I applied {total_artifact_calls} change(s) to the dashboard"
                                            + (
                                                (
                                                    f" (saved as v{_saved_version}), but the last automatic check "
                                                    "found problems that are not confirmed fixed yet. I then hit"
                                                    if _saved_version is not None else
                                                    ", but the last automatic check found problems that "
                                                    "are not confirmed fixed yet. I then hit"
                                                ) if _problems else (
                                                    f" — it's saved and working at v{_saved_version} — and then hit"
                                                    if _saved_version is not None else ", then hit"
                                                )
                                            )
                                            + f" this turn's limit of {max_total_artifact_calls} artifact "
                                            "updates, so the remaining requested change was deferred rather than "
                                            + (
                                                "applied. Ask me to continue and I'll fix the reported problems."
                                                if _problems else
                                                "applied. Nothing is broken and nothing was lost. Ask me to continue and "
                                                "I'll pick up the rest."
                                            )
                                        )
                                    return await _refuse_before_dispatch(_refusal_obs)

                                if _verifying:
                                    verification_state["calls"] += 1
                                    if verification_state["calls"] > 12:
                                        return await _refuse_before_dispatch({"summary": "Interactive verification call budget reached. Report the checks completed and unresolved scope.", "success": False})
                                if _repairing and tool_name == "edit_artifact":
                                    verification_state["repairs"] += 1
                                    if verification_state["repairs"] > 2:
                                        return await _refuse_before_dispatch({"summary": "Verification repair budget reached. Report the unresolved behavior.", "success": False})

                                try:
                                    self._run_efficiency.add_tool_call(tool_name, tool_input)
                                except Exception:
                                    pass
                                _set_action_stage(_inv, "waiting_db_lock_to_start")
                                async with self._tool_db_lock:
                                    _set_action_stage(_inv, "recording_start")
                                    # A call that names a private connection makes the
                                    # run private before it executes: a run stopped or
                                    # killed mid-call is already closed to other people.
                                    await self._note_private_content(
                                        [{"tool_name": tool_name, "tool_input": tool_input}])
                                    # Start tool execution tracking
                                    if tool_execution is None:
                                        tool_execution = await self.project_manager.start_tool_execution_from_models(
                                            self.db,
                                            agent_execution=self.current_execution,
                                            plan_decision_id=current_plan_decision.id if current_plan_decision else None,
                                            tool_name=tool_name,
                                            tool_action=action.type,
                                            tool_input_model=tool_input,
                                            provider_call_id=getattr(action, "id", None),
                                            provider_name=getattr(action, "provider", None),
                                            provider_signature=getattr(action, "signature", None),
                                            action_index=tool_index,
                                        )
                                    # Telemetry: tool started
                                    try:
                                        _start_props = {
                                            "agent_execution_id": str(self.current_execution.id),
                                            "tool_name": tool_name,
                                            "tool_action": action.type,
                                            "platform": self.platform,
                                        }
                                        # MCP calls are dispatched through one meta-tool
                                        # (execute_mcp); the actual downstream tool/server
                                        # lives in the call's own arguments, not the outer
                                        # tool_name, so surface it here instead of adding a
                                        # separate per-MCP-tool event.
                                        if tool_name == "execute_mcp" and isinstance(tool_input, dict):
                                            _start_props["mcp_tool_name"] = tool_input.get("tool_name")
                                            _start_props["mcp_connection_id"] = tool_input.get("connection_id")
                                        await telemetry.capture(
                                            "agent_tool_started",
                                            _start_props,
                                            user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                                            org_id=str(self.organization.id) if self.organization else None,
                                        )
                                    except Exception:
                                        pass
                        
                                    # Emit tool start event
                                    seq = await self.project_manager.next_seq(self.db, self.current_execution)
                                    await self._emit_sse_event(SSEEvent(
                                        event="tool.started",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=seq,
                                        data={
                                            "tool_name": tool_name,
                                            "arguments": tool_input,
                                            "block_id": _block_id_for_action,
                                            "tool_execution_id": str(tool_execution.id) if tool_execution is not None else None,
                                            # The card offers "Run in background" after 60 s.
                                            "backgroundable": _bg_wait_s is not None,
                                        }
                                    ))
                                    if self._teams_conversation_id:
                                        from app.services.platform_adapters import teams_stream
                                        teams_stream.notify_tool_started(
                                            self._teams_conversation_id, str(self.system_completion_id), tool_name,
                                            tool_input.get("title") if isinstance(tool_input, dict) else None,
                                        )

                                    _set_action_stage(_inv, "preparing_context")
                                    # Refresh warm context to include the latest planner decision blocks in messages,
                                    # for tools that read it. Tools that never touch the context view or hub
                                    # (MCP calls, file reads, web fetch) keep the loop's view: rebuilding it
                                    # cost ~25-30 ms per call for a result nothing reads.
                                    if not _tool_ignores_turn_context(tool_name):
                                        try:
                                            _view = await self._refresh_warm_traced("pre_tool_decision_blocks", loop_index=loop_index)
                                        except Exception:
                                            pass
                                    # The schema block is NOT rebuilt here. It used
                                    # to be rebuilt before every tool call with
                                    # with_stats=True, which re-read TableStats —
                                    # and those are written *during the run* by
                                    # emit_table_usage on every step creation. So
                                    # the largest section of the prompt changed
                                    # after each create_data, for a usage counter
                                    # ticking 12 -> 13, and no cache prefix below
                                    # the system block could ever survive a step.
                                    # The run-start render plus the focus-change
                                    # re-render (see _rendered_focus_key) already
                                    # cover every case where the CONTENT actually
                                    # changes; a counter is not content.
                                    # Refresh history summary with updated context
                                    history_summary = self.context_hub.get_history_summary(self.context_hub.observation_builder.to_dict())

                                    # RUN TOOL with enhanced context tracking
                                    runtime_ctx = {
                                        "db": self.db,
                                        "session_maker": self._session_maker,
                                        "organization": self.organization,
                                        "user": getattr(self.head_completion, 'user', None) if self.head_completion else None,
                                        "settings": self.organization_settings,
                                        "report": self.report,
                                        "run_agent_ids": self._run_agent_ids(),
                                        # Same gate as the submit_<list> tools (conversation switch,
                                        # sub-agent profile): create_data offers `lists` to code only then.
                                        "list_writes_allowed": bool(getattr(self, "_list_tool_routing", None)),
                                        # create_data ends with the deterministic chart and
                                        # hands its visualization inference back as a task
                                        # (runtime_ctx["viz_refinement"]), tracked below.
                                        "defer_viz_inference": self._defer_viz_inference_for_run(),
                                        "run_agents": list(self.data_sources or []),
                        "deferred_mcp_tools": getattr(self, "_deferred_mcp_tools", None) or [],
                        "deferred_builtin_tools": self._deferred_builtin_entries(),
                                        "response_locale": getattr(self, "response_locale", None),
                                        "head_completion": self.head_completion,
                                        "system_completion": self.system_completion,
                                        "memory_injected_ids": getattr(self, "_memory_injected_ids", []),
                                        "memory_trace": getattr(self, "_memory_trace", {}),
                                        "widget": self.widget,
                                        "step": self.step,
                                        "current_widget": _inv.current_widget,
                                        "current_query": _inv.current_query,
                                        "current_step": _inv.current_step,
                                        "current_step_id": _inv.current_step_id,
                                        "project_files": await self._get_project_files(),
                                        "agent_files": getattr(self, "agent_files", None) or [],
                                        "project_manager": self.project_manager,
                                        "model": self.model,
                                        STEP_LEDGER_KEY: self._step_read_ledger(loop_index),
                                        "reasoning_effort": tool_effort(getattr(self, "_reasoning_effort", None)),
                                        "small_model": self.small_model,
                                        "routing_controller": self._routing_controller,
                                        "sigkill_event": self.sigkill_event,
                                        "observation_context": self.context_hub.observation_builder.to_dict(),
                                        "context_view": _view,
                                        "context_hub": self.context_hub,
                                        "ds_clients": self.codegen_clients,
                                        # See note at the other runtime_ctx build
                                        # site: serialize tool-side shared-session
                                        # reads across parallel tool batches.
                                        "tool_db_lock": self._tool_db_lock,
                                        # Short-lived sessions for tool-side READS that must not
                                        # touch the shared session (see _tool_db_lock).
                                        "read_session_maker": self._session_maker,
                                        "loaded_agent_ids": self.loaded_agent_ids,
                                        "used_agent_ids": self.used_agent_ids,
                                        "agent_picks": self.agent_picks,
                                        "used_connection_ids": self.used_connection_ids,
                                        "_file_enum_seen": self._file_enum_seen,
                                        "excel_files": self.analysis_files,
                                        "training_build_id": self.training_build_id,  # For training mode instruction creation
                                        "agent_execution_id": str(self.current_execution.id) if self.current_execution else None,
                                        "small_model": self.small_model,
                                        "mode": self.mode,  # Current agent mode (chat/training/deep) for tool access control
                                        "sub_agent_id": self._sub_agent_id,
                                        "is_eval_run": self.is_eval_run,
                                        "platform": self.platform,
                                        "platform_context": self.platform_context,
                                        "tool_call_id": str(tool_execution.id) if tool_execution else None,
                                        "usage_limit_context": self.usage_limit_context,
                                        "secrets": await self._get_run_secrets(),
                                        "verification_group_id": tool_input.get("_verification_group_id"),
                                        "artifact_check_run": self._artifact_check_run_for_execution(),
                                        "planner_phase": "main",
                                        "planner_round_index": loop_index,
                                        "sub_agent_can_review_messages": (
                                            loop_index + 1 < step_limit and
                                            (self._sub_agent_tokens_exhausted_at is None or
                                             loop_index < self._sub_agent_tokens_exhausted_at + 1)
                                        ),
                                        "pending_officejs_registry": pending_officejs_registry,
                                    }

                                    # Emit generic output event for tools that stream results (inspect_data)
                                    if tool_name == "inspect_data":
                                        # Ensure streaming stdout is enabled by default for this tool
                                        pass


                                async def emit(ev: dict):
                                    # Streaming side-effects (query/step/viz creation) write through
                                    # the shared session guard; created objects land on _inv so a
                                    # concurrent sibling invocation can't cross-attribute them.
                                    async with self._single_writer_guard():
                                        await self._handle_streaming_event(tool_name, ev, tool_input, inv=_inv)
                                    # Forward events to UI — keyed by block/tool_execution so the
                                    # frontend can route concurrent streams to the right card.
                                    if ev.get("type") in ["tool.progress", "tool.error", "tool.partial", "tool.stdout", "tool.confirmation"]:
                                        seq_ev = await self.project_manager.next_seq(self.db, self.current_execution)
                                        await self._emit_sse_event(SSEEvent(
                                            event=ev.get("type", "tool.progress"),
                                            completion_id=str(self.system_completion_id),
                                            agent_execution_id=str(self.current_execution.id),
                                            seq=seq_ev,
                                            data={
                                                "tool_name": tool_name,
                                                "payload": ev.get("payload", {}),
                                                "block_id": _block_id_for_action,
                                                "tool_execution_id": str(tool_execution.id) if tool_execution is not None else None,
                                            }
                                        ))

                                _set_action_stage(_inv, "waiting_db_lock_before_run")
                                async with self._tool_db_lock:
                                    # Release the pooled connection before the (often
                                    # multi-second) tool / code execution so it isn't held
                                    # idle-in-transaction while the pool starves.
                                    await self._release_db_between_steps()

                                _set_action_stage(_inv, "running_tool")
                                with tracer.start_as_current_span("agent.tool_run") as span:
                                    span.set_attribute("tool.name", tool_name)
                                    span.set_attribute("agent.loop_index", loop_index)
                                    if self.report is not None:
                                        span.set_attribute("report.id", str(self.report_id))
                                    if tool_execution is not None:
                                        span.set_attribute("tool_execution.id", str(tool_execution.id))
                                    runtime_ctx["reasoning_callback"] = self._coder_reasoning_callback(_block_id_for_action)
                                    # A tool whose input names its agents (create_data …)
                                    # makes its own LLM calls under them. Scoped to this
                                    # call, so parallel siblings don't see each other's.
                                    _qa = getattr(self, "_question_agents", None)
                                    _agent_token = None
                                    if _qa is not None and agent_ids_from_tool_input(tool_name, tool_input):
                                        _agent_token = self._stamp_agent_name(
                                            _qa.value_during(tool_name, tool_input, self._question_agent_pool())
                                        )
                                    try:
                                        if _bg_wait_s is not None:
                                            tool_result = await self._run_backgroundable(
                                                tool, tool_name, tool_input, runtime_ctx, emit,
                                                tool_execution, _inv, _bg_wait_s,
                                            )
                                        else:
                                            tool_result = await self.tool_runner.run(tool, tool_input, runtime_ctx, emit)
                                    finally:
                                        if _agent_token is not None:
                                            reset_llm_identity(_agent_token)
                                    span.set_attribute("tool.result_type", type(tool_result).__name__)
                                # The agent an MCP call went through. Recorded here, not
                                # read back from the output: a call that timed out has none.
                                _via_agent_id = (runtime_ctx.get("_mcp_via_agent") or {}).get("id")
                                if _via_agent_id and tool_execution is not None:
                                    tool_execution.agent_ids = [str(_via_agent_id)]
                                # A detached call: the planner gets the synthetic
                                # running_in_background result; the job's finalizer
                                # does the output handling and the row's final write.
                                _bg_job_detached = isinstance(tool_result, dict) and bool(tool_result.get("detached"))


                                # Capture training_build_id if set by create_instruction tool
                                if runtime_ctx.get("training_build_id") and not self.training_build_id:
                                    self.training_build_id = runtime_ctx["training_build_id"]

                                # create_data's deferred visualization inference (if any).
                                # Tracked once the step/visualization/tool execution it
                                # refines are known (after tool.finished below).
                                _viz_refine_task = runtime_ctx.pop("viz_refinement", None)

                                # create_list / edit_list changed this report's lists: swap the
                                # submit_<slug> tools so the model can fill the new schema in
                                # THIS run. Deliberate exception to the register-once rule
                                # (docs/design/structured-extraction.md §7.2): the prefix cache
                                # is re-primed once, on the user's explicit approval.
                                if runtime_ctx.pop("lists_changed", None):
                                    async with self._tool_db_lock:
                                        await self._register_list_tools(refresh=True)

                                # Extract observation, output, and sub_timings from tool result
                                if isinstance(tool_result, dict) and "observation" in tool_result:
                                    observation = tool_result["observation"]
                                    tool_output = tool_result.get("output")
                                    tool_sub_timings = tool_result.get("sub_timings")
                                else:
                                    observation = tool_result
                                    tool_output = None
                                    tool_sub_timings = None

                                if tool_input.get("_verification_group_id"):
                                    for payload in (tool_output, observation):
                                        if isinstance(payload, dict):
                                            payload["verification_group_id"] = tool_input["_verification_group_id"]

                                # Compact and slim carry only the artifact essentials.
                                # A failed build or edit loads the full authoring
                                # reference into the system prompt for the rest of
                                # the run, and the failure says so; a first build
                                # that validates never pays for it.
                                if (
                                    isinstance(observation, dict)
                                    and not observation.get("stopped")
                                    and _observation_failed(observation)
                                    and self._authoring_guide_due(tool_name)
                                ):
                                    from app.ai.context_profiles import with_authoring_guide_note
                                    self._authoring_guide_shown = True
                                    observation = with_authoring_guide_note(observation)
                                    if isinstance(tool_result, dict) and "observation" in tool_result:
                                        tool_result["observation"] = observation
                                    logger.info("[agent] authoring reference loaded after a failed %s (profile %s)",
                                                tool_name, self._context_profile)

                                # Handle tool outputs and manage widget/step state. Writes
                                # go through _writes_session(), so the shared-session lock
                                # is only needed when that is self.db (single-writer).
                                _set_action_stage(_inv, "saving_output")
                                if not _bg_job_detached:
                                    async with self._single_writer_guard():
                                        await self._handle_tool_output(tool_name, tool_input, observation, tool_output, inv=_inv)

                                _set_action_stage(_inv, "waiting_db_lock_to_finish")
                                async with self._tool_db_lock:
                                    _set_action_stage(_inv, "recording_result")
                                    # Extract created objects from observation, with fallback to orchestrator state
                                    created_widget_id = None
                                    if observation and "widget_id" in observation:
                                        created_widget_id = observation["widget_id"]
                                    created_step_id = None if _bg_job_detached else resolve_created_step_id(
                                        tool_name, observation, _inv.current_step_id,
                                    )

                                    # No per-tool warm refresh here: its view only fed the token
                                    # meter and the post-tool snapshot, and a batch of N tools
                                    # did N of them under _tool_db_lock. Both now come from the
                                    # one post-batch refresh ("post_tool_next_iteration").

                                    _name_query(tool_name, observation, created_step_id, _inv.current_query)

                                    # Build created_visualization_ids with fallback to orchestrator state
                                    created_visualization_ids = (observation.get("created_visualization_ids") if observation else None)
                                    if not created_visualization_ids and getattr(_inv, 'current_visualization', None) and not _bg_job_detached:
                                        created_visualization_ids = [str(_inv.current_visualization.id)]

                                    # Finish tool execution tracking + update the related
                                    # completion block — both run in one background task so
                                    # the next loop iteration's planner call can start
                                    # immediately. Order matters: the tool_executions INSERT
                                    # must land before the completion_blocks UPDATE (which
                                    # sets the FK to tool_executions.id).
                                    # We set the tool_execution fields here first so the
                                    # synchronous tool.finished SSE below can read in-memory
                                    # values like duration_ms; the bg task only handles the
                                    # DB writes and the block.upsert SSE.
                                    _success_flag = bool(
                                        observation
                                        and not _observation_failed(observation)
                                        and not (observation and observation.get("stopped"))
                                    )
                                    _error_msg = _observation_error_message(observation)
                                    _summary = observation.get("summary", "") if observation else ""

                                    # Data tools persist their complete result in the
                                    # created Step. Keep only the bounded UI projection
                                    # in ToolExecution so future report opens never
                                    # store/read/transfer a second copy of every row.
                                    _stored_tool_output = tool_output
                                    if created_step_id and isinstance(tool_output, dict):
                                        from app.serializers.completion_v2 import project_tool_result_for_ui
                                        _stored_tool_output = project_tool_result_for_ui(tool_output)

                                    # Mutate the in-memory tool_execution synchronously so
                                    # downstream sync code (tool.finished SSE) can read its
                                    # final fields. The actual DB INSERT happens in bg.
                                    try:
                                        if _bg_job_detached:
                                            self._configure_background_tool_execution(tool_execution, observation, tool_output)
                                        else:
                                            self.project_manager._configure_finished_tool_execution(
                                                tool_execution,
                                                result_model=_stored_tool_output,
                                                summary=_summary,
                                                created_widget_id=created_widget_id,
                                                created_step_id=created_step_id,
                                                created_visualization_ids=created_visualization_ids,
                                                error_message=_error_msg,
                                                success=_success_flag,
                                                sub_timings_json=tool_sub_timings,
                                                observation=observation,
                                            )
                                    except AttributeError:
                                        # Fallback if helper isn't wired yet — keep behavior
                                        await self.project_manager.finish_tool_execution_from_models(
                                            self.db,
                                            tool_execution=tool_execution,
                                            result_model=_stored_tool_output,
                                            summary=_summary,
                                            created_widget_id=created_widget_id,
                                            created_step_id=created_step_id,
                                            created_visualization_ids=created_visualization_ids,
                                            error_message=_error_msg,
                                            context_snapshot_id=None,
                                            success=_success_flag,
                                            sub_timings_json=tool_sub_timings,
                                            observation=observation,
                                        )

                                    # Post-tool context snapshot: saved after the batch from the
                                    # post-batch view (not user-facing, not needed for the next loop).
                                    _post_snap_tool_exec_ids.append(str(tool_execution.id))

                                    # Telemetry: tool finished (in-memory counters — no IO)
                                    self._tool_call_counts[tool_name] += 1
                                    if tool_name == "execute_mcp" and isinstance(tool_input, dict):
                                        _mcp_name = tool_input.get("tool_name")
                                        if _mcp_name:
                                            self._mcp_tool_call_counts[_mcp_name] += 1
                                    try:
                                        _tool_props = {
                                            "agent_execution_id": str(self.current_execution.id),
                                            "tool_name": tool_name,
                                            "status": "error" if _observation_failed(observation) else "success",
                                            "duration_ms": getattr(tool_execution, "duration_ms", None),
                                            "platform": self.platform,
                                        }
                                        # Model-routing detail: route_model's own observation already
                                        # carries from/to model + reason, so surface it on this same
                                        # event instead of adding a dedicated routing event.
                                        if tool_name == "route_model" and isinstance(observation, dict):
                                            _tool_props["routed"] = observation.get("routed")
                                            _tool_props["from_model"] = observation.get("from_model")
                                            _tool_props["to_model"] = observation.get("model")
                                            _tool_props["routing_reason"] = observation.get("reason")
                                        # Same idea for MCP: surface the actual downstream
                                        # tool/server, mirroring the agent_tool_started event.
                                        if tool_name == "execute_mcp" and isinstance(tool_input, dict):
                                            _tool_props["mcp_tool_name"] = tool_input.get("tool_name")
                                            _tool_props["mcp_connection_id"] = tool_input.get("connection_id")
                                        await telemetry.capture(
                                            "agent_tool_finished",
                                            _tool_props,
                                            user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                                            org_id=str(self.organization.id) if self.organization else None,
                                        )
                                    except Exception:
                                        pass

                                    # Persist tool_executions (INSERT) + completion_blocks
                                    # (UPDATE with FK → tool_executions.id) in one bg task.
                                    # Order matters: the INSERT must land first or the
                                    # FK reference fails on Postgres. Both run in the same
                                    # bg session so they share a transaction-ish boundary.
                                    # The block.upsert SSE moves into the bg task too —
                                    # serialize_block_v2 needs the block in DB.
                                    _bg_comp_id = str(self.system_completion_id)
                                    _bg_exec_id = str(self.current_execution.id)
                                    _bg_tool_exec = tool_execution  # in-memory, configured

                                    # Bind per-action block_id eagerly so the bg closure sees this iteration's value
                                    _bg_block_id_local = _block_id_for_action
                                    _persist_tool_task = None
                                    async def _bg_persist_tool(_block_id=_bg_block_id_local):
                                        from app.models.agent_execution import AgentExecution as _AE
                                        from app.models.completion import Completion as _Comp
                                        _max_retries = 5
                                        _retry_delay = 0.5
                                        for _attempt in range(_max_retries):
                                            try:
                                                SessionLocal = self._session_maker
                                                async with SessionLocal() as bg_db:
                                                    bg_exec = await bg_db.get(_AE, _bg_exec_id)
                                                    bg_comp = await bg_db.get(_Comp, _bg_comp_id)
                                                    if not (bg_exec and bg_comp):
                                                        return
                                                    # Atomic INSERT(tool_executions) + UPDATE(completion_blocks)
                                                    # in a single transaction: previously these were two
                                                    # separate commits, and a failure between them left the
                                                    # block's FK NULL on every subsequent refresh.
                                                    block = await self.project_manager.commit_tool_and_attach_block(
                                                        bg_db, bg_comp, bg_exec, _bg_tool_exec,
                                                        block_id=_block_id,
                                                    )
                                                    if block is None:
                                                        return
                                                    try:
                                                        block_schema = await serialize_block_v2(bg_db, block)
                                                        seq_blk = await self.project_manager.next_seq(bg_db, bg_exec)
                                                        await self._emit_sse_event(SSEEvent(
                                                            event="block.upsert",
                                                            completion_id=_bg_comp_id,
                                                            agent_execution_id=_bg_exec_id,
                                                            seq=seq_blk,
                                                            data={"block": block_schema.model_dump()},
                                                        ))
                                                    except Exception as _e:
                                                        logger.warning(
                                                            f"[agent.bg_write] block.upsert serialize/emit failed: {_e!r}"
                                                        )
                                                    return  # success
                                            except Exception as _retry_exc:
                                                _is_lock = "database is locked" in str(_retry_exc) or "PendingRollback" in type(_retry_exc).__name__
                                                if _is_lock and _attempt < _max_retries - 1:
                                                    logger.warning(
                                                        "[agent.bg_write] persist_tool locked, retry %d/%d in %.1fs",
                                                        _attempt + 1, _max_retries, _retry_delay,
                                                    )
                                                    await asyncio.sleep(_retry_delay)
                                                    _retry_delay = min(_retry_delay * 2, 4.0)
                                                    continue
                                                raise

                                    # Single-writer mode: persist sync on the dedicated
                                    # write session — no bg task, no retries, no race
                                    # because no other writer is running concurrently.
                                    # Legacy mode keeps the bg-task + retry pattern.
                                    if self._use_single_write_session() and self._writes is not None:
                                        try:
                                            from app.models.agent_execution import AgentExecution as _AE
                                            from app.models.completion import Completion as _Comp
                                            sw_exec = await self._writes.get(_AE, _bg_exec_id)
                                            sw_comp = await self._writes.get(_Comp, _bg_comp_id)
                                            if sw_exec and sw_comp:
                                                block = await self.project_manager.commit_tool_and_attach_block(
                                                    self._writes, sw_comp, sw_exec, _bg_tool_exec,
                                                    block_id=_bg_block_id_local,
                                                )
                                                if block is not None:
                                                    try:
                                                        block_schema = await serialize_block_v2(self._writes, block)
                                                        seq_blk = await self.project_manager.next_seq(self._writes, sw_exec)
                                                        await self._emit_sse_event(SSEEvent(
                                                            event="block.upsert",
                                                            completion_id=_bg_comp_id,
                                                            agent_execution_id=_bg_exec_id,
                                                            seq=seq_blk,
                                                            data={"block": block_schema.model_dump()},
                                                        ))
                                                    except Exception as _e:
                                                        logger.warning(
                                                            f"[agent.single_writer] persist_tool block.upsert emit failed: {_e!r}"
                                                        )
                                        except Exception as _persist_exc:
                                            logger.error(
                                                f"[agent.single_writer] persist_tool failed: {_persist_exc!r}",
                                                exc_info=True,
                                            )
                                    else:
                                        _persist_tool_task = self._schedule_bg_write("persist_tool", _bg_persist_tool())
                                    if _bg_job_detached:
                                        # The job's finalizer writes only after this
                                        # turn's own write of the row has landed.
                                        from app.ai.runner.background import registry as _bg_registry
                                        _bg_job = _bg_registry.get(str(tool_execution.id))
                                        if _bg_job is not None:
                                            if _persist_tool_task is not None:
                                                _persist_tool_task.add_done_callback(lambda _t, _j=_bg_job: _j.handoff_done.set())
                                            else:
                                                _bg_job.handoff_done.set()
                                    # Rebuild transcript — coalesced with any pending
                                    # rebuild from the post-plan_decision path above.
                                    # Single-writer mode runs sync on self._writes.
                                    if not await self._rebuild_completion_sync_if_single_writer():
                                        self._request_rebuild_transcript()

                                    _set_action_stage(_inv, "finishing")
                                    # Emit tool.finished with result
                                    _is_stopped = bool(observation and observation.get("stopped"))
                                    _tool_status = "stopped" if _is_stopped else ("error" if _observation_failed(observation) else "success")
                                    if _bg_job_detached:
                                        _tool_status = "background"
                                    seq_fin = await self.project_manager.next_seq(self.db, self.current_execution)
                                    safe_result_json = None
                                    if tool_output is not None:
                                        try:
                                            from app.serializers.completion_v2 import project_tool_result_for_ui
                                            safe_result_json = json.loads(json.dumps(
                                                project_tool_result_for_ui(tool_output),
                                                default=str,
                                            ))
                                        except Exception:
                                            safe_result_json = {"summary": observation.get("summary", "") if observation else ""}
                                    await self._emit_sse_event(SSEEvent(
                                        event="tool.finished",
                                        completion_id=str(self.system_completion_id),
                                        agent_execution_id=str(self.current_execution.id),
                                        seq=seq_fin,
                                        data={
                                            "tool_name": tool_name,
                                            "tool_execution_id": str(tool_execution.id) if tool_execution is not None else None,
                                            "block_id": _block_id_for_action,
                                            "status": _tool_status,
                                            "result_summary": observation.get("summary", "") if observation else "",
                                            # Include query_id for hydration in frontend previews when available
                                            "result_json": ({**safe_result_json, "query_id": (str(_inv.current_query.id) if getattr(_inv, "current_query", None) else None), "created_visualization_ids": created_visualization_ids} if isinstance(safe_result_json, dict) else safe_result_json),
                                            "duration_ms": tool_execution.duration_ms,
                                            "sub_timings_json": _timing_split(tool_execution),
                                            "created_widget_id": created_widget_id,
                                            "created_step_id": created_step_id,
                                            "created_visualization_ids": created_visualization_ids,
                                        }
                                    ))

                                    if _viz_refine_task is not None:
                                        self._track_viz_refinement(
                                            _viz_refine_task,
                                            tool_execution_id=str(tool_execution.id) if tool_execution is not None else None,
                                            step_id=created_step_id if _success_flag else None,
                                            visualization_id=(
                                                str(created_visualization_ids[0])
                                                if _success_flag and created_visualization_ids else None
                                            ),
                                            persist_task=_persist_tool_task,
                                            provisional_view=(tool_output or {}).get("view") if isinstance(tool_output, dict) else None,
                                            provisional_data_model=(tool_output or {}).get("data_model") if isinstance(tool_output, dict) else None,
                                        )
                                        _viz_refine_task = None

                                    # Emit instructions.context if the tool loaded related instructions
                                    try:
                                        _tool_instructions = (safe_result_json or {}).get("related_instructions") if isinstance(safe_result_json, dict) else None
                                        if _tool_instructions:
                                            _tool_instr_items = [
                                                {
                                                    "id": i.get("id"),
                                                    "title": i.get("title"),
                                                    "category": i.get("category"),
                                                    "load_mode": i.get("load_mode"),
                                                    "load_reason": "table_reference",
                                                    "source_type": i.get("source_type"),
                                                }
                                                for i in _tool_instructions
                                            ]
                                            seq_ti = await self.project_manager.next_seq(self.db, self.current_execution)
                                            await self._emit_sse_event(SSEEvent(
                                                event="instructions.context",
                                                completion_id=str(self.system_completion_id),
                                                agent_execution_id=str(self.current_execution.id),
                                                seq=seq_ti,
                                                data={
                                                    "source": f"tool:{tool_name}",
                                                    "instructions": _tool_instr_items,
                                                }
                                            ))
                                            # Persist tool-loaded instructions to completion JSON (append, deduplicate)
                                            try:
                                                from sqlalchemy.orm.attributes import flag_modified
                                                comp_data = self.system_completion.completion if isinstance(self.system_completion.completion, dict) else {}
                                                existing = comp_data.get("loaded_instructions") or []
                                                existing_ids = {li.get("id") for li in existing}
                                                for ti in _tool_instr_items:
                                                    if ti.get("id") and ti["id"] not in existing_ids:
                                                        existing.append({"id": ti["id"], "load_mode": ti.get("load_mode"), "load_reason": ti.get("load_reason")})
                                                        existing_ids.add(ti["id"])
                                                comp_data["loaded_instructions"] = existing
                                                self.system_completion.completion = comp_data
                                                flag_modified(self.system_completion, "completion")
                                            except Exception:
                                                pass
                                    except Exception:
                                        pass


                                return {
                                    "index": tool_index,
                                    "tool_name": tool_name,
                                    "tool_input": tool_input,
                                    "action": action,
                                    "observation": observation,
                                    "tool_output": tool_output,
                                    "tool_execution": tool_execution,
                                    "block_id": _block_id_for_action,
                                    # A detached call's created objects are drafts its
                                    # finalizer still owns: never adopt them.
                                    "inv": None if _bg_job_detached else _inv,
                                    "created_widget_id": created_widget_id,
                                    "created_step_id": created_step_id,
                                    "created_visualization_ids": created_visualization_ids,
                                    "skipped": False,
                                }

                            # ---- Dispatch: serial by default, concurrent when enabled ----
                            async def _run_for_batch(_ti: int, _act, _bid, _inv):
                                return await _run_one(_ti, _act, _bid, _inv, view)

                            outcomes = await self._dispatch_action_batch(
                                actions_list, _action_block_ids, _run_for_batch,
                            )

                            # ---- Aggregate outcomes (in action order, matching serial semantics) ----
                            apply_failure_strategy_policy(
                                approach_failures,
                                round_index=loop_index,
                                outcomes=outcomes,
                            )
                            hold_batched_reaction(outcomes)
                            for _o in outcomes:
                                # Most skipped actions are non-events for breaker
                                # accounting.  A policy may, however, reject an
                                # action with a terminal answer (artifact budget is
                                # one example).  That outcome must reach the normal
                                # analysis_complete finalizer or the planner will
                                # request the refused action until the step limit.
                                if _o.get("skipped") and not self._outcome_ends_run(_o):
                                    # The provider emitted this call even though
                                    # local policy refused to dispatch it. Pair it
                                    # with the explicit error result so the native
                                    # transcript remains structurally valid.
                                    self._buffer_transcript_part(_o)
                                    continue
                                _obs = _o.get("observation")
                                _tn = _o.get("tool_name")
                                if _tn:
                                    self._turn_tools.add(_tn)
                                _ti_args = _o.get("tool_input")
                                if _tn == "finish_subtask" and isinstance(_obs, dict) and _obs.get("analysis_complete"):
                                    self._sub_agent_finished = True
                                if _tn == "delegate" and isinstance(_obs, dict) and _obs.get("sub_agent_id"):
                                    self._wave_pending = True
                                if _tn == "submit_list" and isinstance(_obs, dict):
                                    if not hasattr(self, "_list_save_failures"):
                                        self._list_save_failures = {}
                                    _lsa = list_save_failure_action(
                                        self._list_save_failures,
                                        _ti_args.get("list_id") if isinstance(_ti_args, dict) else None,
                                        _observation_failed(_obs),
                                    )
                                    if _lsa == "warn":
                                        _obs["repeat_warning"] = list_save_failure_note(LIST_SAVE_WARN_AT)
                                    elif _lsa == "stop":
                                        _lerr = _obs.get("error")
                                        _obs.update({
                                            "analysis_complete": True,
                                            "final_answer": list_save_failure_final_answer(
                                                _obs.get("list_name"),
                                                _lerr.get("errors") if isinstance(_lerr, dict) else None,
                                            ),
                                        })
                                if _tn in ARTIFACT_BUILD_TOOLS and isinstance(_obs, dict):
                                    _aba = artifact_build_failure_action(
                                        artifact_build_failures, _observation_failed(_obs),
                                    )
                                    if _aba == "warn":
                                        _obs["repeat_warning"] = artifact_build_failure_note(ARTIFACT_BUILD_WARN_AT)
                                    elif _aba == "stop":
                                        _aerr = _obs.get("error")
                                        analysis_done = True
                                        _obs.update({
                                            "analysis_complete": True,
                                            "final_answer": artifact_build_failure_final_answer(
                                                _aerr.get("message") if isinstance(_aerr, dict) else _aerr,
                                            ),
                                        })
                                if not _observation_failed(_obs):
                                    action_signature = f"{_tn}:{json.dumps(_ti_args, sort_keys=True)}"
                                    successful_tool_actions.append(action_signature)
                                    # Escalate identical repeats gently: first
                                    # repeat gets a corrective note and the turn
                                    # CONTINUES (the model can use the result it
                                    # already has); only a further repeat ends the
                                    # turn. Ending on the first repeat executed
                                    # perfectly recoverable turns mid-plan.
                                    _repeat = repeated_call_action(
                                        successful_tool_actions, max_repeated_successes
                                    )
                                    if _repeat == "nudge":
                                        _obs["repeat_warning"] = repeated_call_nudge(_tn)
                                    elif _repeat == "stop" and self._is_sub_agent and not self._sub_agent_finished and self._sub_agent_finish_nudges < 1:
                                        # A sub-agent's deliverable is its record. Ending
                                        # the turn here left the breaker's own text as the
                                        # synthesized summary (seen live: three children
                                        # re-saving the same note). Spend the one finish
                                        # nudge instead; a further repeat still stops.
                                        self._sub_agent_finish_nudges += 1
                                        _obs["repeat_warning"] = (
                                            repeated_call_nudge(_tn)
                                            + " You are a sub-agent and you are repeating yourself: stop here and call "
                                            "finish_subtask NOW with what you have (outcome=partial if unsure)."
                                        )
                                        _obs["error"] = {"code": "finish_subtask_required", "message": "repeated call; finish_subtask not called"}
                                    elif _repeat == "stop":
                                        analysis_done = True
                                        _obs.update({
                                            "analysis_complete": True,
                                            "final_answer": repeated_call_final_answer(_tn, max_repeated_successes)
                                        })

                                    # Count it for the loop guard; a create_data call
                                    # that produced a query this turn already ran
                                    # twice gets a warning, a further repeat ends the
                                    # turn.
                                    if isinstance(_obs, dict) and not _obs.get("analysis_complete"):
                                        _lg = loop_guard.record(_tn, _ti_args, _obs, _o.get("tool_output"))
                                        if _lg:
                                            if _lg.get("repeat_warning") and _obs.get("repeat_warning"):
                                                _lg["repeat_warning"] = f"{_obs['repeat_warning']} {_lg['repeat_warning']}"
                                            _obs.update(_lg)
                                            if _lg.get("analysis_complete"):
                                                analysis_done = True

                                    # Count executed artifact generations toward the
                                    # per-turn cost cap (enforced pre-execution above).
                                    # The old consecutive-same-tool breaker that lived
                                    # here force-ended the turn after two edits with a
                                    # canned "created and rendered successfully" — but
                                    # two different edits in one turn is a normal,
                                    # convergent plan, and free-text edit prompts never
                                    # repeat verbatim, so "same tool twice" was noise,
                                    # not a loop signal. Loops are covered by the
                                    # identical-args repeat guard above, the failure
                                    # breaker, the step limit, and the budget cap.
                                    if _tn in ("create_artifact", "edit_artifact"):
                                        total_artifact_calls += 1
                                        # The optional visual refinement is spent
                                        # only when it saved a version.
                                        artifact_refinement_budget.record(
                                            _tn, _ti_args if isinstance(_ti_args, dict) else {},
                                            saved=isinstance(_obs, dict) and _obs.get("success") is not False
                                            and _obs.get("version") is not None)
                                        # Remember what actually landed: a budget
                                        # refusal must be able to name the saved
                                        # state ("v8 is saved") instead of
                                        # reporting a bare failure, which reads
                                        # to the user as a broken dashboard.
                                        if isinstance(_obs, dict):
                                            _v = _obs.get("version")
                                            if _v is not None:
                                                last_artifact_state["version"] = _v
                                            _aid = _obs.get("artifact_id")
                                            if _aid:
                                                last_artifact_state["artifact_id"] = _aid
                                            # Unchanged when absent: a later cosmetic edit
                                            # (no check) must not hide earlier problems.
                                            # Nor may a check that could not run
                                            # (unavailable: outage, time budget, skip,
                                            # check_failed): it confirms nothing, so only a
                                            # check that ran replaces recorded problems.
                                            _auto = (_obs.get("verification_hint") or {}).get("automatic_check")
                                            if isinstance(_auto, dict) and _auto.get("status") and (
                                                _auto["status"] != "unavailable"
                                                or last_artifact_state.get("automatic_check_status")
                                                not in ("problems_found", "not_verified")
                                            ):
                                                last_artifact_state["automatic_check_status"] = _auto["status"]

                                if _obs and _obs.get("analysis_complete"):
                                    analysis_done = True
                                    if _obs.get("terminal_execution_error"):
                                        completion_errored = True

                                    # If tool provides final_answer, update completion and block content
                                    final_answer_from_tool = _obs.get("final_answer")
                                    if final_answer_from_tool and self.system_completion:
                                        # Update completion message
                                        await self.project_manager.update_message(
                                            self.db, self.system_completion, message=final_answer_from_tool
                                        )
                                        # Update block content so UI shows it
                                        if current_plan_decision:
                                            current_plan_decision.final_answer = final_answer_from_tool
                                            current_plan_decision.analysis_complete = True
                                            try:
                                                block = await self.project_manager.upsert_block_for_decision(
                                                    self.db, self.system_completion, self.current_execution, current_plan_decision
                                                )
                                                await self.project_manager.rebuild_completion_from_blocks(
                                                    self.db, self.system_completion, self.current_execution
                                                )
                                                # Emit updated block to frontend
                                                if block:
                                                    block_schema = await serialize_block_v2(self.db, block)
                                                    seq_blk = await self.project_manager.next_seq(self.db, self.current_execution)
                                                    await self._emit_sse_event(SSEEvent(
                                                        event="block.upsert",
                                                        completion_id=str(self.system_completion_id),
                                                        agent_execution_id=str(self.current_execution.id),
                                                        seq=seq_blk,
                                                        data={"block": block_schema.model_dump()}
                                                    ))
                                            except Exception:
                                                pass

                                    await self._settle_viz_refinements(wait=True, reason="tool_final_answer")
                                    # Emit completion.finished immediately so UI updates.
                                    # Drain pending bg writes in the BACKGROUND — the
                                    # user-visible content has already streamed; the
                                    # drain is just rebuild_completion_from_blocks +
                                    # tool_execution FK persistence and shouldn't
                                    # gate the "answer ready" signal. See the
                                    # analysis_complete branch above for full rationale.
                                    if self.system_completion and not completion_finished_emitted:
                                        await self.project_manager.update_completion_status(
                                            self.db,
                                            self.system_completion,
                                            'error' if completion_errored else 'success'
                                        )
                                        if not completion_errored:
                                            await self._emit_citations()
                                        if self.event_queue:
                                            await self.event_queue.put(SSEEvent(
                                                event="completion.finished",
                                                completion_id=str(self.system_completion_id),
                                                data={"status": "error" if completion_errored else "success"}
                                            ))
                                        completion_finished_emitted = True
                                        asyncio.create_task(
                                            self._drain_then_signal_answer(),
                                            name="agent.post_finished_drain",
                                        )

                                # Track tool observation for history
                                try:
                                    meta = self.registry.get_metadata(_tn)
                                    if not meta or getattr(meta, "observation_policy", "on_trigger") != "never":
                                        self.context_hub.observation_builder.add_tool_observation(_tn, _ti_args, _obs, loop_index=loop_index)
                                except Exception:
                                    pass
                                # Same step, recorded as typed transcript parts.
                                # Buffered rather than appended directly so a
                                # parallel batch lands as ONE assistant turn
                                # with N calls; the buffer is flushed by
                                # _flush_transcript_batch on the next iteration.
                                self._buffer_transcript_part(_o)
                                # Focus follows use: the first successful data query
                                # against an agent commits it as the report's focus
                                # (discovery via search never persists anything).
                                try:
                                    await self._persist_focus_on_use(_tn, _ti_args, _obs)
                                except Exception:
                                    logger.exception("focus-on-use persist failed")
                            # Every run, not only folder runs: an Auto run has no
                            # pins, so observed use is what lets the console's
                            # agent filter ("runs involving X") find it.
                            # Second pass, for connections a tool resolved itself
                            # (used_connection_ids) and tables its result named.
                            await self._note_private_content(outcomes)
                            from app.services.folder_monitoring import record_used_agents
                            await record_used_agents(self.db, self.current_execution.id, self.data_sources,
                                                     outcomes, self.used_agent_ids)
                            # A tool may have attached an agent (set_report_agents,
                            # create_agent): it is part of the run's exposure now.
                            await self._record_exposure()
                            self._note_question_agents(outcomes)

                            observation = self._carry_substantive_observation(
                                observation,
                                self._aggregate_batch_observation(outcomes, _dropped_actions),
                                outcomes,
                            )
                            self._adopt_invocation_outcomes([_o for _o in outcomes if not _o.get("skipped")])

                            # Reset invalid retry counter
                            invalid_retry_count = 0

                            # Refresh for next iteration
                            view = await self._refresh_warm_traced("post_tool_next_iteration", loop_index=loop_index)
                            await self._update_context_token_metadata(view)
                            # The next iteration starts from this view unless something can change the
                            # warm sections first (a steer message, or sub-agents launched below).
                            self._carried_warm_view = None if self._wave_pending else view
                            if _post_snap_tool_exec_ids:
                                await self._save_post_tool_snapshots(view, list(_post_snap_tool_exec_ids))
                            # NOTE: schemas_excerpt is deliberately NOT recomputed here.
                            # It used to be reassigned from `view.static.schemas.render()`,
                            # which bypassed _render_schemas_with_roster() and so:
                            #   1. dropped the roster/focus policy from loop 1 onward —
                            #      every attached agent's full schema shipped regardless
                            #      of report.focused_data_source_ids; and
                            #   2. swapped render_combined()'s <data_source> vocabulary for
                            #      render()'s <agent> vocabulary mid-run, which changed
                            #      messages[0] between iterations and invalidated the
                            #      message prompt cache on every turn (cache_read stayed
                            #      pinned to the system+tools prefix).
                            # `static` is primed once per run and does not change on a warm
                            # refresh, so the value from the pre-loop render at the top of
                            # main_execution is already correct; a genuine focus change is
                            # handled by the _current_focus_key() re-render in the loop head.
                            history_summary = self.context_hub.get_history_summary(self.context_hub.observation_builder.to_dict())

                            # Refresh active_artifact after tools that create/edit artifacts
                            if any(_o.get("tool_name") in ("create_artifact", "edit_artifact") for _o in outcomes):
                                active_artifact = await self._get_active_artifact()

                            # Sub-agents recorded by this batch's delegate calls start now,
                            # once every sibling exists (a fast child must not fire the
                            # fan-in before its wave is complete).
                            if self._wave_pending:
                                await self._launch_pending_sub_agents()

                            # End of dispatch — exit the planner stream so the outer
                            # agent loop runs the next planner iteration.
                            break

                    # If planner finalized analysis, stop the outer loop as well
                    if analysis_done:
                        break
                except Exception as _loop_exc:
                    # A view carried from before the crash may hold state the
                    # rollback below discards: the retry rebuilds from what
                    # was persisted.
                    self._carried_warm_view = None
                    # ---- Loop-level rescue ------------------------------------------
                    # An unexpected error in one iteration must not kill the whole
                    # run. Roll back the (possibly poisoned) session, then retry the
                    # loop from the latest persisted context — everything the run did
                    # so far is already in completion blocks / tool executions, so the
                    # next planner turn resumes mid-flight rather than from scratch.
                    # When the retry budget (org setting agent_loop_retries) is
                    # exhausted, escalate to the LLM fallback chain before giving up.
                    try:
                        from app.services.usage_policy_service import UsageLimitExceeded as _UsageLimitExceeded
                    except Exception:
                        _UsageLimitExceeded = ()
                    if isinstance(_loop_exc, _UsageLimitExceeded):
                        raise  # org budget exhausted — a retry only spends more of it
                    if self.sigkill_event.is_set():
                        break  # user stopped the run; nothing to rescue
                    logger.warning(
                        f"[agent] loop iteration {loop_index} crashed: {_loop_exc!r}",
                        exc_info=True,
                    )
                    # Session hygiene FIRST (everything below writes through it).
                    # Roll back only when the transaction is actually poisoned:
                    # rollback() expires every instance in the session, and an
                    # async lazy-load on an expired object raises MissingGreenlet
                    # — so an unnecessary rollback would sabotage the retry it
                    # is meant to enable. After a genuine rollback, eagerly
                    # re-load the objects (and relationships) the loop reads via
                    # plain attribute access. A best-effort path that rolled
                    # back on its own (its session left active again) leaves
                    # the same expired objects behind, so reload those too —
                    # otherwise every retry dies on the same MissingGreenlet.
                    try:
                        if not self.db.is_active:
                            await self.db.rollback()
                        await self._reload_expired_run_state()
                    except Exception:
                        logger.warning("[agent] reloading run state after a crash failed", exc_info=True)
                    # Close the crashed iteration's skeleton block so the UI doesn't
                    # keep an empty in-progress planning card (NameError-safe: the
                    # closure only exists once an iteration reached its planner turn).
                    try:
                        await _cancel_skeleton_block("loop_error")
                    except Exception:
                        pass
                    try:
                        from app.ai.llm.errors import classify as _loop_classify
                        _loop_err_payload = _loop_classify(
                            _loop_exc,
                            provider=getattr(getattr(self.model, "provider", None), "provider_type", None) or "unknown",
                            model=getattr(self.model, "model_id", None) if self.model else None,
                        ).to_dict()
                    except Exception:
                        _loop_err_payload = {"code": "unknown", "summary": "Agent loop error", "provider_message": str(_loop_exc)}
                    # Context overflow: shrink the trim budget / force compaction
                    # BEFORE deciding to retry, so the retried iteration builds a
                    # provably smaller prompt instead of replaying the overflow.
                    if _loop_err_payload.get("code") == "context_length":
                        try:
                            await self._handle_context_overflow(_loop_err_payload.get("provider_message"))
                        except Exception:
                            logger.warning("[agent] context overflow handling failed", exc_info=True)
                    # A PII block would be refused again: never retried.
                    if loop_error_retry_count < max_loop_retries and _loop_err_payload.get("code") != "pii_blocked":
                        loop_error_retry_count += 1
                        try:
                            seq = await self.project_manager.next_seq(self.db, self.current_execution)
                            await self._emit_sse_event(SSEEvent(
                                event="planner.retry",
                                completion_id=str(self.system_completion_id),
                                agent_execution_id=str(self.current_execution.id),
                                seq=seq,
                                data={
                                    "reason": "loop_error",
                                    "attempt": loop_error_retry_count,
                                    "max_attempts": max_loop_retries,
                                    "message": run_failure_text(_loop_exc),
                                },
                            ))
                        except Exception:
                            pass
                        observation = {
                            "summary": (
                                f"Recovered from an internal error (attempt {loop_error_retry_count}/{max_loop_retries}). "
                                "Continue from the current state — work already persisted is intact; do not redo it."
                            ),
                            "error": {"code": "loop_error", "message": str(_loop_exc)},
                        }
                        continue
                    # Retry budget exhausted — walk the fallback chain (force=True:
                    # loop errors may classify as 'unknown', and at this point a model
                    # switch is preferable to killing the run). For a context overflow
                    # a same-size model would just reject the same conversation, so
                    # the walk only considers candidates with a strictly larger
                    # window than the model that overflowed.
                    _fb_model = None
                    if self._fallback_controller is not None:
                        _fb_min_window = None
                        if _loop_err_payload.get("code") == "context_length":
                            _fb_min_window = getattr(self.model, "context_window_tokens", None) if self.model else None
                        try:
                            _fb_model = self._fallback_controller.next_candidate(
                                _loop_err_payload.get("code", "unknown"), force=True,
                                min_context_window=_fb_min_window,
                            )
                        except Exception:
                            logger.warning("[fallback] loop-rescue candidate selection failed", exc_info=True)
                    if _fb_model is not None:
                        await self._persist_fallback_switch(_fb_model, _loop_err_payload, loop_index)
                        loop_error_retry_count = 0
                        observation = {
                            "summary": (
                                "Recovered from repeated internal errors by switching models. "
                                "Continue from the current state — work already persisted is intact; do not redo it."
                            ),
                            "error": {"code": "loop_error", "message": str(_loop_exc)},
                        }
                        continue
                    if invalid_retry_count and last_llm_error and isinstance(_loop_exc, SQLAlchemyError):
                        # The provider was failing before the database did: that
                        # is the cause the user can act on.
                        raise RuntimeError(last_llm_error) from _loop_exc
                    raise
            else:
                # range(step_limit) ran dry with no terminal break: no final
                # answer, no terminal error. Historically this fell through to
                # the default-'success' finalizer — production runs with 100
                # blank planner decisions and zero tools were recorded as
                # successful turns. Mark it so the finalizer reports an error.
                planner_steps_exhausted = True
                self._planner_steps_exhausted = True
                completion_errored = True
                logger.warning(
                    "[agent] planner step limit (%s) exhausted without a terminal decision",
                    step_limit,
                )

            # === Post-analysis tasks ===
            # Runs once after the outer loop exits, regardless of whether the
            # terminating decision had an action (e.g. create_data with
            # analysis_complete=True) or was a final_answer-only decision.
            if self._is_sub_agent:
                # A child run writes a record, not knowledge: no harness, no
                # check-ins, no instruction suggestions.
                pass
            elif self.mode == "training":
                # Training mode: finalize the build with all created instructions
                await self._finalize_training_build()
            else:
                # Normal mode: Run knowledge harness sub-loop if triggers fired.
                # Harness creates/edits instructions and submits them as a draft AI build for review.
                # Skipped when the turn ended in an error — a failed completion
                # must not spawn further LLM work or extra blocks — and when the
                # conversation or request declined it (suggest_instructions=false).
                try:
                    res = (
                        {"decision": False}
                        # A private run (personal mailbox, chat or drive) writes no
                        # instruction drafts: those are reviewed by other people.
                        if completion_errored or await self._run_is_private() or self._request_disables("suggest_instructions")
                        else await self._should_suggest_instructions(prev_tool_name_before_last_user)
                    )
                    if res.get("decision", False):
                        await self._run_knowledge_harness(
                            res.get("conditions", []),
                            session_maturity=res.get("session_maturity"),
                        )
                except Exception as _harness_exc:
                    logger.warning(f"[agent] knowledge harness dispatch failed: {_harness_exc!r}")

                # Agent check-ins: a separate, silent planning step (not a
                # harness tool — the harness only runs on its own triggers and
                # emits visible blocks). Setting off → no task, no LLM call.
                # Eligibility (human-initiated turn only) and the planner run in
                # a background task with its own session: no SSE, no blocks.
                try:
                    if not completion_errored and self._checkins_enabled():
                        from app.services.checkin_service import checkin_service as _checkins
                        from app.core.fire_and_forget import spawn as _spawn
                        _spawn(_checkins.dispatch_after_turn(
                            organization_id=str(self.organization.id) if self.organization else None,
                            user_id=self._asker_user_id,
                            report_id=self.report_id,
                            head_completion_id=str(self.head_completion.id) if self.head_completion else None,
                            system_completion_id=str(self.system_completion_id) if self.system_completion else None,
                            small_model_id=str(getattr(self.small_model or self.model, "id", "") or "") or None,
                        ))
                except Exception as _checkin_exc:
                    logger.warning(f"[agent] checkin dispatch failed: {_checkin_exc!r}")

            # Final context snapshot: the context as last built (what the last
            # planner call saw). Rebuilding it here re-ran every warm builder
            # only to add the answer just written — which the transcript holds.
            view = self.context_hub.get_view()
            await self._update_context_token_metadata(view)

            # Save final context snapshot in background (not user-facing).
            _final_snap_exec_id = str(self.current_execution.id)
            _final_snap_data = self._build_slim_context_snapshot(view, top_k_schema=self.top_k_schema)
            async def _bg_final_snap():
                try:
                    from app.models.agent_execution import AgentExecution as _AE
                    async with self._writes_session() as bg_db:
                        bg_exec = await bg_db.get(_AE, _final_snap_exec_id)
                        if bg_exec:
                            await self.project_manager.save_context_snapshot(
                                bg_db, agent_execution=bg_exec,
                                kind="final", context_view_json=_final_snap_data,
                            )
                except Exception as _e:
                    logger.warning(f"[agent] final_snap failed: {_e!r}")
            if self._use_single_write_session():
                await _bg_final_snap()
            else:
                asyncio.create_task(_bg_final_snap())
            
            # The report title is generated at prompt time now, not here — it
            # was kicked off from _start_title_generation before the planner
            # ran, and streamed to the UI as soon as it landed. Nothing left to
            # do at the end of the turn; the finally awaits the task.

            # Follow-up suggestions (web sessions only, when org setting is on).
            # Generated INLINE here — not as a fire-and-forget task like the title
            # — so it's reliable: self.db is alive and the SSE event is enqueued
            # before main_execution returns (i.e. before [DONE]). Persisted on the
            # completion so the chips also survive a page reload.
            # Skip when the turn ended on an error — suggesting follow-ups under
            # an error message reads as if the turn succeeded.
            try:
                if (
                    not completion_errored
                    and self._follow_ups_enabled()
                    and self.system_completion
                    and not self._is_trivial_turn(bool(successful_tool_actions))
                ):
                    await self._generate_and_emit_follow_ups()
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"Follow-up suggestions failed: {e}")

            # Late scoring (non-blocking): capture context string and observation snapshot, then run in isolated session
            try:
                final_messages_context = await self.context_hub.get_messages_context(max_messages=20)
            except Exception:
                final_messages_context = ""
            observation_snapshot = self.context_hub.observation_builder.to_dict()
            # Scoring judges the quality of an ANSWER; an errored turn has none,
            # and every skipped auxiliary call keeps a failing provider from
            # burning further quota.
            if not completion_errored:
                asyncio.create_task(self._run_late_scoring_background(final_messages_context, observation_snapshot))

            # Finish agent execution. A turn whose completion errored (planner
            # retries exhausted, step limit hit) must not record a successful
            # execution — production traces used to show 100 blank decisions,
            # zero tools, and an agent_execution marked 'success'.
            if self.sigkill_event.is_set():
                status = 'sigkill'
            elif completion_errored:
                status = 'error'
            else:
                status = 'success'
            await self._flush_instruction_usage()
            await self._stamp_memory_trace()
            await self.project_manager.finish_agent_execution(
                self.db,
                agent_execution=self.current_execution,
                status=status,
            )
            # Bump conversation activity so the finalized turn re-floats the report
            # to the top of the list. Targeted UPDATE by id (not a mutation of
            # self.report, which may be detached from self.db here — see the title
            # generation note below) and best-effort so it never fails the turn.
            try:
                if self.report is not None:
                    await self.db.execute(
                        sa_update(Report)
                        .where(Report.id == str(self.report_id))
                        .values(last_activity_at=datetime.utcnow())
                    )
                    await self.db.commit()
            except Exception as e:
                logger.warning(f"Failed to bump report last_activity_at: {e}")
            # Telemetry: agent execution completed. Token totals come from
            # token_usage_json, already computed by finish_agent_execution()
            # just above — no extra query/IO here, just reading the field.
            try:
                _exec_props = {
                    "agent_execution_id": str(self.current_execution.id),
                    "status": status,
                    "model_id": getattr(self.model, "model_id", None),
                    "platform": self.platform,
                    "iterations": self._iteration_count,
                    "tool_call_counts": dict(self._tool_call_counts),
                    "total_tool_calls": sum(self._tool_call_counts.values()),
                    "mcp_tool_call_counts": dict(self._mcp_tool_call_counts),
                }
                _token_usage = getattr(self.current_execution, "token_usage_json", None) or {}
                if _token_usage:
                    _exec_props["prompt_tokens"] = _token_usage.get("prompt_tokens")
                    _exec_props["completion_tokens"] = _token_usage.get("completion_tokens")
                    _exec_props["total_tokens"] = _token_usage.get("total_tokens")
                await telemetry.capture(
                    "agent_execution_completed",
                    _exec_props,
                    user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                    org_id=str(self.organization.id) if self.organization else None,
                )
            except Exception:
                pass
            
            # Background visualization inferences still in flight (a run that
            # ended through the step limit, a stop, a terminal tool...).
            # A stop doesn't wait: what is still running is cancelled and its
            # pending flag cleared, so no figure keeps waiting for it.
            await self._settle_viz_refinements(
                wait=True, reason="run_end",
                timeout_s=0.0 if self.sigkill_event.is_set() else None,
            )

            # Update system completion status and emit event if not already done.
            # Success case is typically handled earlier in the analysis_complete block for faster UI response.
            # Drain runs in the background (post-finished) — see comment in
            # the analysis_complete branch above for rationale.
            if self.system_completion and not completion_finished_emitted:
                if self.sigkill_event.is_set():
                    completion_status = 'stopped'
                elif planner_steps_exhausted:
                    completion_status = 'error'
                else:
                    completion_status = 'success'
                _finished_error = None
                if planner_steps_exhausted and completion_status == 'error':
                    _exh_msg = (
                        f"Stopped after reaching the maximum number of planning steps ({step_limit}) "
                        "without completing the request."
                    )
                    _finished_error = {"code": "planner_step_limit", "message": _exh_msg}
                    try:
                        if isinstance(self.system_completion.completion, dict):
                            self.system_completion.completion = {
                                **self.system_completion.completion,
                                "error": _finished_error,
                            }
                        await self.project_manager.update_message(
                            self.db, self.system_completion, message=_exh_msg
                        )
                    except Exception as _exh_exc:
                        logger.warning(f"[agent] step-limit completion update failed: {_exh_exc!r}")
                await self.project_manager.update_completion_status(
                    self.db,
                    self.system_completion,
                    completion_status
                )

                # The sources the answer cites, before it is reported done.
                if completion_status != 'error':
                    await self._emit_citations()

                # Emit completion finished event
                if self.event_queue:
                    finished_event = SSEEvent(
                        event="completion.finished",
                        completion_id=str(self.system_completion_id),
                        data=(
                            {"status": completion_status, "error": _finished_error}
                            if _finished_error else {"status": completion_status}
                        )
                    )
                    await self.event_queue.put(finished_event)
                completion_finished_emitted = True
                asyncio.create_task(
                    self._drain_then_signal_answer(),
                    name="agent.post_finished_drain",
                )

            # If a build-time trigger scheduled a background compaction this
            # run, let it land before the stream closes: the context.compacted
            # SSE must beat [DONE], and dropping the reference here would risk
            # GC'ing the task mid-write. It overlapped the run, so this await
            # is usually a no-op; the timeout keeps a stuck summarizer from
            # pinning the turn open.
            _compaction_task = getattr(self, "_compaction_task", None)
            if _compaction_task is not None and not _compaction_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(_compaction_task), timeout=45)
                except Exception as e:
                    logger.warning(f"Background compaction still pending at turn end: {e}")
            # Carry this run's calibrated token anchor to the next run.
            await self._persist_ctx_anchor()

        except Exception as e:
            # Handle errors and finish execution with error status
            if self.current_execution:
                error_payload = {"message": str(e), "type": type(e).__name__}
                try:
                    await self._flush_instruction_usage()
                except Exception:
                    logger.debug("instruction usage not recorded for a failed turn", exc_info=True)
                await self._stamp_memory_trace()
                await self.project_manager.finish_agent_execution(
                    self.db,
                    agent_execution=self.current_execution,
                    status='error',
                    error_json=error_payload,
                )
                # Telemetry: agent execution failed
                try:
                    await telemetry.capture(
                        "agent_execution_failed",
                        {
                            "agent_execution_id": str(self.current_execution.id),
                            "error_type": type(e).__name__,
                        },
                        user_id=str(getattr(self.head_completion, 'user_id', None)) if hasattr(self.head_completion, 'user_id') and self.head_completion.user_id else None,
                        org_id=str(self.organization.id) if self.organization else None,
                    )
                except Exception:
                    pass
                # Persist error on completion and latest block for UI
                try:
                    # Update completion record with status and message
                    if self.system_completion:
                        await self.project_manager.update_completion_status(self.db, self.system_completion, 'error')
                        await self.project_manager.update_message(self.db, self.system_completion, message=error_payload.get('message'), reasoning=None)
                    # Mark last block as error with message
                    await self.project_manager.mark_error_on_latest_block(self.db, self.current_execution, error_payload.get('message'))
                except Exception:
                    pass
            
            # Update system completion status on error
            if self.system_completion:
                await self.project_manager.update_completion_status(
                    self.db, 
                    self.system_completion, 
                    'error'
                )
            try:
                await self._viz_refinements.cancel_all()
            except Exception:
                pass
            # Emit a final completion.finished event with error details for UI consumption.
            # Best-effort drain of bg writes — bounded so we don't hang the error path.
            try:
                await self._drain_bg_writes(timeout_s=3.0)
            except Exception:
                pass
            try:
                if self.event_queue:
                    await self.event_queue.put(SSEEvent(
                        event="completion.finished",
                        completion_id=str(self.system_completion_id) if self.system_completion else None,
                        data={
                            "status": "error",
                            "error": error_payload,
                        }
                    ))
            except Exception:
                pass
            raise
        finally:
            self._presence(False)
            await self._record_exposure()
            # Sub-agent child: close the sub_agents row exactly once (record +
            # envelope, write-back to the parent's delegate tool execution,
            # wave decrement, fan-in when last). Runs on every exit path.
            if self._is_sub_agent:
                try:
                    await self._finalize_sub_agent()
                except Exception:
                    logger.exception("[agent] sub-agent finalize failed")
            # Let the prompt-time title task finish (and enqueue its SSE event)
            # before the stream closes. Runs on the error path too: a turn that
            # failed still deserves a titled report in the sidebar.
            await self._await_title_generation()
            try:
                from app.ai.tools.implementations._browser_common import session_manager
                if self.current_execution:
                    await session_manager.close_execution(self.current_execution.id)
            except Exception:
                logger.debug("Browser execution cleanup failed", exc_info=True)
            # Drop the ambient LLM usage attribution set at run start.
            reset_usage_attribution(_attribution_token)
            reset_query_tag_scope(_query_tag_token)
            _query_executions.reset_attribution(_slot_attribution_token)
            if _identity_token is not None:
                reset_llm_identity(_identity_token)
            # Single-writer mode: drop the self._writes alias. self.db's
            # lifecycle is owned by the caller (FastAPI dependency); we
            # only ever aliased to it, never opened/owned a separate
            # session. So nothing to close here.
            # Safety net: no background inference outlives the run (each
            # end path above has already settled; this only catches leaks).
            try:
                await self._viz_refinements.cancel_all()
            except Exception:
                pass
            self._writes = None
            self._run_over.set()
            # Cleanup
            try:
                websocket_manager.remove_handler(self._handle_completion_update)
            except Exception:
                pass
            # Schedule the quota flush as a fire-and-forget bg task so it
            # cannot stall the response. Per-LLM-call writes are now
            # buffered on the context (cheap in-memory adds) instead of
            # taking a SELECT FOR UPDATE on the counter row, so a single
            # flush at end-of-run is sufficient. If session_maker is None
            # or pending=0 the flush is a no-op.
            if self.usage_limit_context is not None:
                async def _bg_flush(_ctx=self.usage_limit_context):
                    try:
                        await _ctx.flush()
                    except Exception:
                        logger.debug("usage_limit_context flush failed", exc_info=True)
                try:
                    asyncio.create_task(_bg_flush(), name="agent.quota_flush")
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Sub-agents (docs/design/sub-agents.md)
    # ------------------------------------------------------------------
    async def _bind_sub_agent(self) -> None:
        """Child run start: load the sub_agents row, link the execution to the
        parent, narrow the catalog to the profile and remember the budget."""
        from app.models.sub_agent import SubAgentRun
        from app.ai.sub_agent_profiles import allowed_tools, get_profile
        from app.services.sub_agent_service import sub_agent_limits, sub_agent_service
        if not self._sub_agent_id:
            logger.warning("[agent] subagent mode without a sub_agent_id; running with the default catalog")
            return
        row = await self.db.get(SubAgentRun, str(self._sub_agent_id))
        if row is None:
            logger.warning("[agent] sub_agents row %s not found", self._sub_agent_id)
            return
        limits = sub_agent_limits(self.organization_settings)
        profile = get_profile(row.profile)
        allowed = allowed_tools(profile)
        self._sub_agent = {
            "id": str(row.id), "wave_id": str(row.wave_id), "title": row.title, "profile": row.profile,
            "goal": row.goal, "context": row.context, "max_steps": row.max_steps or limits["max_steps"],
            "max_tokens": int(limits.get("max_tokens") or 0),
            "agent_ids": list(row.agent_ids_json or []), "addendum": profile.addendum,
        }
        self._sub_agent_allowed_tools = allowed
        try:
            self.planner.tool_catalog = [t for t in self.planner.tool_catalog if t.name in allowed]
        except Exception:
            logger.warning("[agent] could not narrow the sub-agent catalog", exc_info=True)
        # Focus the child on the agents it was given (a subset of the report's).
        try:
            ids = [str(a) for a in (row.agent_ids_json or [])]
            if ids and self.report is not None and len(ids) < len(getattr(self.report, "data_sources", None) or []):
                # In-memory only: the child's focus must never be written back
                # onto the user's report (set_committed_value leaves the row clean).
                from sqlalchemy.orm.attributes import set_committed_value
                set_committed_value(self.report, "focused_data_source_ids", ids)
        except Exception:
            pass
        try:
            await sub_agent_service.bind_child_execution(
                self.db, sub_agent_id=str(row.id),
                execution_id=str(self.current_execution.id) if self.current_execution else None,
            )
        except Exception:
            logger.warning("[agent] bind_child_execution failed", exc_info=True)

    async def _apply_sub_agent_planner_input(self, planner_input, *, loop_index: int, step_limit: int) -> None:
        """Both roles: the parent gets the <sub_agents> block and its delegation
        posture; a child loses conversation-level context and gets its goal,
        profile addendum and remaining budget."""
        from app.services.sub_agent_service import sub_agent_posture, sub_agent_service
        from app.services.sub_agent_message_service import sub_agent_message_service
        await self._release_db_between_steps()
        if self._is_sub_agent:
            await self._await_sub_agent_answer()
        if self.sigkill_event.is_set():
            return
        from app.dependencies import async_session_maker
        agent_messages = []
        delegation_context = ""
        if not self._is_sub_agent and self._sub_agents_enabled and self.report is not None:
            try:
                delegation_context = await sub_agent_service.context_block(self.db, str(self.report_id))
            except Exception:
                logger.debug("[agent] sub_agents context block failed", exc_info=True)
            await self._release_db_between_steps()
        if self._is_sub_agent or delegation_context:
            async with (self._session_maker or async_session_maker)() as mailbox_db:
                agent_messages = await sub_agent_message_service.receive(
                    mailbox_db, organization_id=str(self.organization.id), report_id=str(self.report_id),
                    recipient=str(self._sub_agent_id) if self._is_sub_agent else 'parent',
                )
        mailbox_context = sub_agent_message_service.render(agent_messages)
        if self._is_sub_agent:
            planner_input.sub_agents_context = mailbox_context
            planner_input.messages_context = ""
            planner_input.history_summary = None
            planner_input.steering_context = None
            planner_input.active_artifact = None
            planner_input.user_memory = None
            planner_input.memory_hint = None
            planner_input.scheduled_context = None
            planner_input.scheduled_tasks_context = None
            planner_input.watches_context = None
            planner_input.broadcasts_context = None
            planner_input.app_activity_context = None
            planner_input.sub_agents_enabled = False
            if self._sub_agent:
                planner_input.sub_agent_title = self._sub_agent.get("title")
                planner_input.sub_agent_profile_addendum = self._sub_agent.get("addendum")
                used = int(loop_index) + 1
                cap = int(self._sub_agent.get("max_tokens") or 0)
                tokens_spent = cap and self._sub_agent_tokens_used >= cap
                if tokens_spent and self._sub_agent_tokens_exhausted_at is None:
                    self._sub_agent_tokens_exhausted_at = int(loop_index)
                planner_input.sub_agent_budget = f"sub-agent step {used} of {step_limit}" + (
                    f"; tokens {self._sub_agent_tokens_used:,} of {cap:,}" if cap else ""
                ) + (
                    " — TOKEN BUDGET SPENT: call finish_subtask NOW with what you have" if tokens_spent
                    else (" — finish NOW with finish_subtask" if used >= step_limit - 1 else "")
                )
            return
        if run_efficiency_enabled():
            planner_input.run_efficiency = self._run_efficiency.render(int(loop_index)) or None
        planner_input.sub_agents_enabled = bool(getattr(self, "_sub_agents_enabled", False))
        planner_input.sub_agent_posture = sub_agent_posture(self.organization_settings)
        if planner_input.sub_agents_enabled and self.report is not None:
            planner_input.sub_agents_context = "\n".join(part for part in (delegation_context, mailbox_context) if part)

    async def _await_sub_agent_answer(self) -> None:
        """Suspend without holding a session or slot; bounded cross-worker polling.
        Stop events interrupt the backoff immediately."""
        from sqlalchemy import update
        from app.models.sub_agent import SubAgentRun, TERMINAL_RUN_STATUSES
        from app.services.sub_agent_service import has_free_child_slot
        from app.services.sub_agent_message_service import sub_agent_message_service
        from app.dependencies import async_session_maker
        if not self._sub_agent_id:
            return
        delay = 0.5
        while not self.sigkill_event.is_set():
            async with (self._session_maker or async_session_maker)() as db:
                row = await db.get(SubAgentRun, str(self._sub_agent_id))
                if row is None or row.status in TERMINAL_RUN_STATUSES:
                    self.sigkill_event.set()
                    return
                question = await sub_agent_message_service.waiting_question(db, str(row.id))
                if question:
                    if row.status == 'running':
                        await db.execute(update(SubAgentRun).where(
                            SubAgentRun.id == row.id, SubAgentRun.status == 'running',
                        ).values(status='waiting'))
                        await db.commit()
                elif row.status != 'waiting':
                    return
                elif await has_free_child_slot(db, row.report_id, settings=self.organization_settings):
                    # Avoid a write lock while the slot is known to be occupied.
                    # Recheck under the same report/wave locks used by launch.
                    await lock_report(db, row.report_id)
                    await lock_wave(db, row.wave_id)
                    if await has_free_child_slot(db, row.report_id, settings=self.organization_settings):
                        resumed = await db.execute(update(SubAgentRun).where(
                            SubAgentRun.id == row.id, SubAgentRun.status == 'waiting',
                        ).values(status='running'))
                        await db.commit()
                        if resumed.rowcount == 1:
                            return
            try:
                await asyncio.wait_for(self.sigkill_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                delay = min(delay * 2, 5.0)

    async def _launch_pending_sub_agents(self) -> None:
        """After a batch holding delegate calls: close the wave and start its children."""
        from app.services.sub_agent_service import sub_agent_service
        self._wave_pending = False
        try:
            await self._drain_bg_writes(timeout_s=5.0)
        except Exception:
            pass
        try:
            wave_id = await sub_agent_service.launch_pending(
                report_id=str(self.report_id),
                parent_completion_id=str(self.system_completion_id),
                settings=self.organization_settings,
                sigkilled=self.sigkill_event.is_set(),
            )
            if wave_id:
                logger.info("[agent] launched sub-agent wave %s", wave_id)
        except Exception:
            logger.exception("[agent] launching sub-agents failed")

    async def _finalize_sub_agent(self) -> None:
        from app.services.sub_agent_service import sub_agent_service
        if not self._sub_agent_id:
            return
        if self.sigkill_event.is_set():
            agent_status = "sigkill"
        else:
            agent_status = getattr(self.current_execution, "status", None) or "success"
        last_text = ""
        try:
            comp = getattr(self.system_completion, "completion", None)
            if isinstance(comp, dict):
                last_text = str(comp.get("content") or "")
        except Exception:
            last_text = ""
        tokens = None
        duration = None
        try:
            tokens = getattr(self.current_execution, "token_usage_json", None)
            duration = getattr(self.current_execution, "total_duration_ms", None)
        except Exception:
            pass
        err = None
        try:
            ej = getattr(self.current_execution, "error_json", None)
            if isinstance(ej, dict):
                err = ej.get("message")
        except Exception:
            pass
        await sub_agent_service.finalize_child(
            sub_agent_id=str(self._sub_agent_id), agent_status=agent_status, last_text=last_text,
            steps_used=int(getattr(self, "_iteration_count", 0) or 0), tokens=tokens,
            execution_id=str(self.current_execution.id) if self.current_execution else None,
            error=err, duration_ms=duration,
            model_name=getattr(self.model, "name", None) or getattr(self.model, "model_id", None),
            steps_exhausted=bool(self._planner_steps_exhausted),
            tokens_exhausted=bool(self._sub_agent_tokens_exhausted),
        )

    async def _build_planner_prompt_text(self, view=None) -> str:
        if view is None:
            view = self.context_hub.get_view()

        # Reuse the query-aware section from prime_static() so the estimate
        # matches the real planner prompt; fall back to a query-less build.
        instructions_section = getattr(getattr(view, "static", None), "instructions", None)
        if instructions_section is None:
            instructions_section = await self.context_hub.instruction_builder.build()
        instructions = instructions_section.render(include_catalog=True)

        history_summary = self.context_hub.get_history_summary(self.context_hub.observation_builder.to_dict())

        agents_roster = None
        try:
            schemas_ctx = await self.context_hub.schema_builder.build(
                with_stats=True,
            )
            schemas_combined, agents_roster = await self._render_schemas_with_roster(schemas_ctx)
        except Exception:
            schemas_combined = view.static.schemas.render() if getattr(view.static, "schemas", None) else ""

        messages_section = await self.context_hub.message_builder.build(max_messages=DEFAULT_CONTEXT_LIMITS["messages_max"])
        messages_context = messages_section.render()

        resources_section = await self.context_hub.resource_builder.build()
        resources_context = resources_section.render()
        try:
            resources_combined_small = resources_section.render_combined(top_k_per_repo=self.top_k_metadata_resources, index_limit=INDEX_LIMIT)
        except Exception:
            resources_combined_small = resources_context

        files_context = view.static.files.render() if getattr(view.static, "files", None) else ""
        mentions_context = (view.warm.mentions.render() if getattr(view.warm, "mentions", None) else "")
        entities_context = (view.warm.entities.render() if getattr(view.warm, "entities", None) else "")
        scheduled_tasks_context = (view.warm.scheduled_tasks.render() if getattr(view.warm, "scheduled_tasks", None) else "")
        watches_context = (view.warm.watches.render() if getattr(view.warm, "watches", None) else "")
        broadcasts_context = (view.warm.broadcasts.render() if getattr(view.warm, "broadcasts", None) else "")
        app_activity_context = (view.warm.app_activity.render() if getattr(view.warm, "app_activity", None) else "")
        available_steps_context = await self._build_available_steps_context()
        _notes_cfg2 = self.organization_settings.get_config("enable_agent_notes") if self.organization_settings else None
        _notes_on = bool(getattr(_notes_cfg2, "value", False)) if _notes_cfg2 is not None else False

        user_message = (self.head_completion.prompt or {}).get("content", "")

        active_artifact = await self._get_active_artifact()

        user_name, user_note, user_memory, user_profile_attributes = await self._resolve_user_profile()
        planner_input = PlannerInput(
            organization_name=self.organization.name,
            artifact_brand=self._planner_brand_note(),
            organization_ai_analyst_name=self.ai_analyst_name,
            timezone=self.org_timezone,
            locale=self.org_locale,
            week_start=self.org_week_start,
            instructions=instructions,
            user_message=user_message,
            schemas_excerpt=None,
            schemas_combined=schemas_combined,
            agents_roster=agents_roster,
            schemas_names_index=None,
            files_context=files_context,
            mentions_context=mentions_context,
            entities_context=entities_context,
            available_steps_context=available_steps_context,
            scheduled_tasks_context=scheduled_tasks_context,
            watches_context=watches_context or None,
            secrets_context=(await self._get_run_secrets()).render_block() or None,
            broadcasts_context=broadcasts_context or None,
            app_activity_context=app_activity_context or None,
            history_summary=history_summary,
            messages_context=messages_context,
            resources_context=resources_context,
            resources_combined=resources_combined_small,
            last_observation=None,
            past_observations=self.context_hub.observation_builder.tool_observations,
            external_platform=self.platform,
            tool_catalog=self.planner.tool_catalog,
            mode=self.mode,
            context_profile=self._prompt_context_profile(),
            authoring_guide_loaded=bool(getattr(self, "_authoring_guide_shown", False)),
            citations_enabled=not self._request_disables("citations"),
            active_artifact=active_artifact,
            limit_row_count=int(self.organization_settings.get_config("limit_row_count").value) if self.organization_settings.get_config("limit_row_count") and self.organization_settings.get_config("limit_row_count").value else None,
            allow_llm_see_data=bool(getattr(self.organization_settings.get_config("allow_llm_see_data"), "value", True)),
            can_view_code=await self._code_visible_for_run(),
            disabled_tools=sorted(self._disabled_tools),
            mcp_tools_enabled=bool(getattr(self.organization_settings.get_config("enable_mcp_tools"), "value", False)) and "execute_mcp" not in self._disabled_tools,
            web_fetch_enabled=bool(getattr(self.organization_settings.get_config("enable_web_fetch"), "value", False)) and "web_fetch" not in self._disabled_tools and "web_fetch" not in self._context_off_tools,
            **self._sandbox_planner_flags(),
            ml_training_enabled=ml_training_settings(self.organization_settings)[0],
            notes_enabled=_notes_on,
            notes_context=(await build_notes_context(self.db, str(self.report_id)) if _notes_on and self.report else None),
            project_context=(await self._build_project_context()),
            monitoring_context=getattr(self, "_monitoring_hint", None),
            model_training_enabled=self._model_training_enabled(),
            training_runs_context=await self._training_runs_context(),
            web_search_enabled=self._web_search_enabled(),
            web_search_domains=self._web_search_domains(),
            scheduled_context=await self._build_scheduled_context(),
            user_name=user_name,
            user_note=user_note,
            user_memory=user_memory,
            memory_hint=self._memory_hint(),
            user_profile_attributes=user_profile_attributes,
            model_id=self._planner_capability_model_id(),
        )

        from app.ai.context.context_hub import trim_context_to_budget
        trim_context_to_budget(
            planner_input,
            model_context_window=getattr(self.model, "context_window_tokens", None),
        )

        self._last_estimate_planner_input = planner_input
        return self.planner.prompt_builder.build_prompt(planner_input)

    def _publish_context_metadata_to_view(self, view=None):
        try:
            if view is not None and isinstance(getattr(view, "meta", None), dict):
                view.meta.update(self.context_hub.metadata.model_dump())
        except Exception:
            pass

    def _record_planner_token_metadata_from_decision(self, decision, view=None):
        """Record prompt token metadata from the actual planner call.

        This keeps live execution metadata useful without rebuilding the full
        planner prompt just to count it.
        """
        try:
            metrics = getattr(decision, "metrics", None)
            token_usage = getattr(metrics, "token_usage", None) if metrics else None
            prompt_tokens = getattr(token_usage, "prompt_tokens", None) if token_usage else None
            self._run_efficiency.add_planner_usage(
                token_usage,
                provider=getattr(getattr(self.model, "provider", None), "provider_type", None),
            )
            if token_usage is not None and self._is_sub_agent:
                # Running total for the sub-agent token cap (sub_agent_max_tokens).
                _total = getattr(token_usage, "total_tokens", None)
                if _total is None:
                    _total = int(prompt_tokens or 0) + int(getattr(token_usage, "completion_tokens", 0) or 0)
                self._sub_agent_tokens_used += int(_total or 0)
            if prompt_tokens is None:
                return
            # Total context the provider processed (Anthropic reports cache
            # reads/writes outside prompt_tokens) — what the usage meter and
            # the context budget's anchor must both see.
            prompt_tokens = total_input_tokens(
                token_usage,
                provider=getattr(getattr(self.model, "provider", None), "provider_type", None),
            ) or int(prompt_tokens or 0)
            self._last_planner_prompt_tokens = prompt_tokens
            try:
                _est = getattr(self, "_last_request_estimate", None)
                self._ctx_anchor.record(prompt_tokens, _est)
                if _est is not None:
                    # The pair from THIS completed request — what gets
                    # persisted. A later request that never reports usage
                    # must not pair its estimate with this actual.
                    self._ctx_anchor_pair = (int(prompt_tokens), int(_est))
            except Exception:
                pass
            metadata = self.context_hub.metadata
            section_sizes = dict(metadata.section_sizes or {})
            section_sizes["_planner_prompt_total"] = prompt_tokens
            metadata.section_sizes = section_sizes
            metadata.total_tokens = prompt_tokens
            self._publish_context_metadata_to_view(view)
        except Exception:
            pass

    async def _update_context_token_metadata(self, view=None):
        try:
            metadata = self.context_hub.metadata
            section_sizes = dict(metadata.section_sizes or {})
            if self._last_planner_prompt_tokens is not None:
                section_sizes["_planner_prompt_total"] = self._last_planner_prompt_tokens
                metadata.section_sizes = section_sizes
                metadata.total_tokens = self._last_planner_prompt_tokens
            elif not metadata.total_tokens and metadata.section_sizes:
                metadata.total_tokens = sum(int(v or 0) for v in metadata.section_sizes.values())
            self._publish_context_metadata_to_view(view)
        except Exception:
            pass

    async def _refresh_warm_traced(self, phase: str, *, loop_index: int | None = None):
        with tracer.start_as_current_span("agent.context_refresh") as span:
            span.set_attribute("agent.context.phase", phase)
            if loop_index is not None:
                span.set_attribute("agent.loop_index", loop_index)
            if self.report is not None:
                span.set_attribute("report.id", str(self.report_id))
            await self.context_hub.refresh_warm()
            view = self.context_hub.get_view()
            # Compaction is decided by the context governor right before each
            # planner request (_govern_context), against the measured prompt —
            # not here, against a rendering of one section.
            return view

    def _schedule_background_fold(self) -> None:
        """Prepare ahead: start one background fold per run once the prompt
        crosses the cheap threshold, so the summary is usually ready before a
        request ever reaches the summarize threshold. Fail-open."""
        if getattr(self, "_compaction_attempted", False):
            return
        try:
            self._compaction_attempted = True
            # Strong reference on self — a bare create_task is only weakly
            # held by the loop and can be GC'd mid-flight (the title-generation
            # lesson). main_execution awaits it before the stream closes.
            self._compaction_task = asyncio.create_task(
                self._run_auto_compaction(force=False, mode="auto_bg"),
                name="agent.context_compaction",
            )
        except Exception as e:
            logger.debug(f"Background fold scheduling skipped: {e}")

    async def _build_context_traced(self, phase: str, *, loop_index: int | None = None):
        with tracer.start_as_current_span("agent.context_build") as span:
            span.set_attribute("agent.context.phase", phase)
            if loop_index is not None:
                span.set_attribute("agent.loop_index", loop_index)
            if self.report is not None:
                span.set_attribute("report.id", str(self.report_id))
            return await self.context_hub.build_context()

    async def _iter_planner_events_with_span(self, planner_input: PlannerInput, loop_index: int):
        # Do not use start_as_current_span here: this async generator yields
        # back to the caller many times, and contextvars-backed "current span"
        # tokens can be detached from a different async context on generator
        # close. A plain span still captures duration/counts without adding
        # OpenTelemetry detach noise.
        # A decision already chose this step: the first tool call (a saved
        # query that answers the request), or the run's end (continue-or-stop).
        # Issue it as this step's decision instead of calling the planner.
        # Everything downstream is the ordinary path.
        pending = getattr(self, "_prehook_pending_decision", None)
        if pending is not None:
            self._prehook_pending_decision = None
            from app.schemas.ai.planner_events import PlannerDecisionEvent
            yield PlannerDecisionEvent(type="planner.decision.final", data=pending)
            return
        span = tracer.start_span("agent.planner_stream")
        span.set_attribute("agent.loop_index", loop_index)
        span.set_attribute("agent.mode", self.mode or "")
        span.set_attribute("agent.tool_catalog.size", len(self.planner.tool_catalog or []))
        if self.report is not None:
            span.set_attribute("report.id", str(self.report_id))
        if self.model is not None:
            span.set_attribute("llm.model_id", getattr(self.model, "model_id", "") or "")
        counts: dict[str, int] = {}
        try:
            async for evt in self.planner.execute(
                planner_input,
                self.sigkill_event,
                thinking=self._thinking_config,
            ):
                event_type = getattr(evt, "type", "unknown")
                counts[event_type] = counts.get(event_type, 0) + 1
                yield evt
        except Exception as exc:
            span.set_status(StatusCode.ERROR, str(exc))
            span.record_exception(exc)
            raise
        finally:
            span.set_attribute("planner.events.total", sum(counts.values()))
            for event_type, count in counts.items():
                span.set_attribute(f"planner.events.{event_type}", count)
            span.end()

    async def _code_visible_for_run(self) -> bool:
        """Whether the human who started this run may see generated code.

        Resolved once per agent run and cached. The agent streams from a
        background task, long after the originating request's context is gone,
        so the request-scoped contextvar used by the REST serializers is not
        available here — the permission has to be resolved from the run's own
        user.

        Reads the cached scalar id, never `head_completion.user`: that
        relationship comes back None (or raises MissingGreenlet) once a
        concurrent commit has expired the instance, and an earlier version of
        this method treated that as "no user, stream normally" — which silently
        disabled the whole gate for real runs while every unit test passed.

        System/non-user runs (schedules, webhooks) have no viewer to protect and
        stream normally.
        """
        if getattr(self, "_code_visible_cache", None) is not None:
            return self._code_visible_cache

        user_id = getattr(self, "_asker_user_id", None)
        if not user_id or self.organization is None:
            # No human asker: a scheduled or webhook run has no one to withhold
            # code from.
            self._code_visible_cache = True
            return True

        try:
            from app.core.permission_resolver import resolve_permissions
            from app.core.code_visibility import can_view_code

            resolved = await resolve_permissions(
                self.db, user_id, str(self.organization.id)
            )
            visible = can_view_code(resolved)
        except Exception:
            # Fail CLOSED. A failed lookup for a known user must not hand them
            # code their role may withhold; the run still works, it just omits
            # the code the REST layer would have redacted anyway.
            logger.warning(
                "code visibility resolution failed for user=%s; withholding code",
                user_id, exc_info=True,
            )
            visible = False

        self._code_visible_cache = visible
        return visible

    async def _emit_sse_event(self, event: SSEEvent):
        """Emit SSE event via event queue and optionally websocket."""
        # Withhold generated code from a viewer without `view_code`. Done at the
        # single emit chokepoint rather than at each of the two forwarding sites,
        # so a third forwarder cannot bypass it.
        try:
            data = getattr(event, "data", None)
            if isinstance(data, dict) and isinstance(data.get("payload"), dict):
                if not await self._code_visible_for_run():
                    from app.core.code_visibility import redact_progress_payload
                    event.data = {
                        **data,
                        "payload": redact_progress_payload(data["payload"], False),
                    }
        except Exception:
            logger.debug("sse code redaction skipped", exc_info=True)

        with tracer.start_as_current_span("agent.sse_enqueue") as span:
            span.set_attribute("sse.event", event.event)
            span.set_attribute("sse.queue_present", bool(self.event_queue))
            if event.seq is not None:
                span.set_attribute("sse.seq", event.seq)
            started = _time.monotonic()
            try:
                # Add to streaming queue for new streaming API
                if self.event_queue:
                    await self.event_queue.put(event)
                span.set_attribute("sse.enqueue_ms", round((_time.monotonic() - started) * 1000.0, 3))
            except Exception as e:
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                logger.info(f"Error emitting SSE event: {e}")

    async def _finalize_training_build(self):
        """Leave the training build in draft for the user to review and approve.

        Called at the end of a training mode session. The build accumulates all
        create_instruction / edit_instruction changes as draft versions; the
        user sees a pill and explicitly approves to promote the build to main.
        Previously this auto-published the build which bypassed human approval.
        """
        if not self.training_build_id:
            logger.info("Training mode ended with no instructions created - no build to finalize")
            return

        try:
            from app.services.build_service import BuildService

            build_service = BuildService()
            build = await build_service.get_build(self.db, self.training_build_id)

            logger.info(
                f"Training build {self.training_build_id} left in draft for user approval "
                f"(status={build.status if build else 'unknown'})"
            )

            if self.event_queue:
                try:
                    await self.event_queue.put(SSEEvent(
                        event="training.build_finalized",
                        completion_id=str(self.system_completion_id) if self.system_completion else None,
                        data={
                            "build_id": self.training_build_id,
                            "status": build.status if build else "draft",
                            "awaiting_approval": True,
                        }
                    ))
                except Exception:
                    pass

        except Exception as e:
            logger.exception(f"Failed to finalize training build {self.training_build_id}: {e}")
            # Still emit an error event so frontend knows something went wrong
            if self.event_queue:
                try:
                    await self.event_queue.put(SSEEvent(
                        event="training.build_error",
                        completion_id=str(self.system_completion_id) if self.system_completion else None,
                        data={
                            "build_id": self.training_build_id,
                            "error": str(e),
                        }
                    ))
                except Exception:
                    pass

    async def _should_suggest_instructions(self, prev_tool_name_before_last_user: Optional[str]) -> Dict[str, object]:
        """Decide whether to run suggest_instructions based on report history.

        Delegates to InstructionTriggerEvaluator for condition evaluation.
        Returns: {"decision": bool, "conditions": [{"name": str, "hint": str}, ...]}
        """
        try:
            # Get user message for condition evaluation
            user_message = ""
            if self.head_completion and self.head_completion.prompt:
                user_message = self.head_completion.prompt.get("content", "")
            
            evaluator = InstructionTriggerEvaluator(
                db=self.db,
                organization_settings=self.organization_settings,
                report_id=str(self.report_id) if self.report else None,
                current_execution_id=str(self.current_execution.id) if self.current_execution else None,
                user_message=user_message,
                mode=self.mode,
                completion_id=str(self.system_completion_id) if self.system_completion else None,
            )
            return await evaluator.evaluate(prev_tool_name_before_last_user)
        except Exception:
            return {"decision": False, "conditions": []}

    def _sandbox_planner_flags(self) -> dict:
        """What create_data's generated code may do (org Sandbox settings), as
        the planner should see it: `browser` needs a browser connection on
        the report, `lists` needs a list this user can submit to (a
        submit_<list> tool), `http` follows the conversation's web_fetch switch."""
        from app.ai.code_execution.sandbox_helpers import sandbox_settings
        from app.ai.tools.implementations._browser_common import get_browser_connection

        sb = sandbox_settings(self.organization_settings)
        routing = getattr(self, "_list_tool_routing", None) or {}
        return {
            "sandbox_web_fetch_enabled": sb.web_fetch and "web_fetch" not in self._disabled_tools and "web_fetch" not in self._context_off_tools,
            "sandbox_browser_enabled": sb.browser and get_browser_connection({"report": self.report}) is not None,
            "sandbox_lists_enabled": sb.lists and bool(routing),
            "sandbox_llm_enabled": sb.llm,
        }

    def _web_search_enabled(self) -> bool:
        """Effective gate for native, provider-executed web search.

        Two layers must agree (per the agreed design):
          1) Org master switch — reuse the existing `enable_web_fetch` setting,
             which governs all outbound web egress for the org.
          2) Per-provider opt-in — `additional_config.enable_web_search`, set by
             an admin only on a provider whose endpoint actually supports the
             Responses `web_search` tool.

        Plus a capability guard: the tool only exists on the OpenAI Responses
        path. That's OpenAI (no custom base_url → Responses client) or Azure
        (routed to the Responses client when enable_web_search is set). Any other
        provider — or an OpenAI provider pinned to a Chat Completions base_url —
        cannot serve it, so we report it disabled to keep the planner directive
        honest.

        The conversation can also switch it off (report.tools web_search=false).
        """
        if "web_search" in self._disabled_tools:
            return False
        try:
            settings = self.organization_settings
            if not settings:
                return False
            org_cfg = settings.get_config("enable_web_fetch")
            if not bool(getattr(org_cfg, "value", False)):
                return False
            provider = getattr(self.model, "provider", None)
            if not provider:
                return False
            add = getattr(provider, "additional_config", None) or {}
            if not bool(add.get("enable_web_search", False)):
                return False
            ptype = getattr(provider, "provider_type", None)
            if ptype == "azure":
                # Web search needs the Responses API, which the admin opts into.
                return bool(add.get("use_responses_api"))
            if ptype == "openai":
                return not bool(add.get("base_url"))
            return False
        except Exception:
            return False

    def _web_search_domains(self) -> list:
        """Domains parsed from URLs in the current user turn, passed to web
        search as filters.allowed_domains so it opens/reads those pages directly
        (open_page) instead of relying on snippet search. Empty when no URL."""
        try:
            head = getattr(self, "head_completion", None)
            msg = (getattr(head, "prompt", None) or {}).get("content", "") if head else ""
            if not msg or "http" not in msg:
                return []
            import re as _re
            hosts = []
            for m in _re.findall(r"https?://([^/\s\"'>]+)", msg):
                h = m.strip().lower()
                if h and h not in hosts:
                    hosts.append(h)
            return hosts[:20]
        except Exception:
            return []

    def _rewrite_native_mcp_action(self, tool_name: str, tool_input):
        """Translate a native MCP tool call into its execute_mcp equivalent.

        Native registration exposes each MCP tool under its own name and schema
        (``mcp__<connection>__<tool>``) so the provider can constrain decoding
        against the server's real schema. Execution is unchanged: the call is
        rewritten here into the gateway's argument shape, so tool policy,
        per-user identity forwarding, result materialization and audit all keep
        running exactly once, on one code path.

        A side benefit worth preserving: the persisted ToolExecution row still
        records ``execute_mcp`` with a ``connection_id``, which is what the
        mcp_failed_then_fixed instruction trigger keys on. Native registration
        therefore does not blind that trigger.

        Unknown ``mcp__`` names pass through untouched and fail normal tool
        resolution, which is the correct outcome for a hallucinated name.
        """
        routing = getattr(self, "_native_mcp_routing", None)
        if not routing or not isinstance(tool_name, str):
            return tool_name, tool_input
        title = None
        if tool_name == "call_tool":
            # A tool found with search_tools: same rewrite, its name and
            # arguments are nested. Unknown names fall through to call_tool,
            # which answers with an error.
            call = tool_input if isinstance(tool_input, dict) else {}
            target = call.get("name")
            if isinstance(target, str) and target not in routing:
                # The short tool name ("find_artist") when it is unambiguous.
                matches = [n for n, r in routing.items() if r.get("tool_name") == target]
                target = matches[0] if len(matches) == 1 else target
            if not isinstance(target, str) or target not in routing:
                return tool_name, tool_input
            tool_name = target
            title = call.get("title") if isinstance(call.get("title"), str) else None
            tool_input = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        if not tool_name.startswith("mcp__"):
            return tool_name, tool_input
        route = routing.get(tool_name)
        if not route:
            return tool_name, tool_input

        args = tool_input if isinstance(tool_input, dict) else {}
        # Every key here belongs to the MCP server: a native tool's schema is
        # the server's own, so nothing is lifted out. In particular `title` must
        # NOT be treated as execute_mcp's cosmetic label the way it is on the
        # gateway path — plenty of real tools take a `title` argument
        # (issue_create requires one), and stripping it makes every such call
        # fail validation for a missing required field.
        rewritten = {
            "connection_id": route["connection_id"],
            "tool_name": route["tool_name"],
            "arguments": dict(args),
        }
        # Only a model-written label (call_tool's title). A made-up "Running X"
        # stayed on screen as the finished call's label.
        if title:
            rewritten["title"] = title
        logger.info("[agent] native mcp call %s -> execute_mcp(%s)", tool_name, route["tool_name"])
        return "execute_mcp", rewritten

    def _run_capability_agents(self) -> list:
        """The run's working set plus the report's attachments (a mid-run
        set_report_agents / create_agent attaches there), de-duplicated."""
        out, seen = [], set()
        pool = list(getattr(self, "data_sources", None) or [])
        try:
            pool += list(getattr(self.report, "data_sources", None) or []) if self.report is not None else []
        except Exception:
            logger.warning("[agent] report agents unavailable for capability gating", exc_info=True)
        for ds in pool:
            key = str(getattr(ds, "id", "") or id(ds))
            if key not in seen:
                seen.add(key)
                out.append(ds)
        return out

    def _run_capabilities(self) -> set:
        """Capabilities that gate the catalog: the run's agents' connectors
        plus the conversation's file space (uploads, project files and agent
        library files back read_file / grep_files with no file connector
        attached)."""
        caps = capabilities_for_agents(self._run_capability_agents())
        try:
            caps |= capabilities_for_report_files(self._has_session_files())
        except Exception:
            logger.warning("[agent] report files unavailable for capability gating", exc_info=True)
        return caps

    def _has_session_files(self) -> bool:
        # Project files count once loaded (_get_project_files caches them);
        # before that only uploads and agent library files are known.
        return (
            bool(getattr(self.report, "files", None))
            or bool(getattr(self, "agent_files", None))
            or bool(getattr(self, "_project_files_cache", None))
            or bool(getattr(self, "_has_folder_files", False))
        )

    def _run_pool_key(self) -> tuple:
        # The file-space flag is part of the key so project files loaded after
        # __init__ re-open the held-back read_file / grep_files.
        agents = tuple(sorted(str(getattr(ds, "id", "")) for ds in self._run_capability_agents()))
        try:
            has_files = self._has_session_files()
        except Exception:
            has_files = False
        return agents + (("files",) if has_files else ())

    def _tool_capability(self, tool_name: str):
        metadata = self.registry.get_metadata(tool_name)
        return getattr(metadata, "requires_capability", None) if metadata else None

    def _refresh_capability_tools(self) -> None:
        """Offer held-back capability tools once a run agent backs them.

        The catalog is built once per turn; an agent attached mid-run (e.g. a
        file source created with create_agent) would otherwise leave its
        read_file / list_files out until the next turn. Only grows the
        catalog, and only with tools that already passed every catalog filter
        (and the sub-agent profile, when this run is a child).
        """
        candidates = getattr(self, "_capability_tool_candidates", None)
        if not candidates:
            return
        key = self._run_pool_key()
        if key == getattr(self, "_capability_pool_key", None):
            return
        self._capability_pool_key = key
        caps = self._run_capabilities()
        allowed = getattr(self, "_sub_agent_allowed_tools", None) if self._is_sub_agent else None
        existing = {t.name for t in (self.planner.tool_catalog or [])}
        added = [
            t for t in candidates
            if self._tool_capability(t.name) in caps
            and t.name not in existing
            and (allowed is None or t.name in allowed)
        ]
        if not added:
            return
        names = {t.name for t in added}
        self._capability_tool_candidates = [t for t in candidates if t.name not in names]
        self.planner.tool_catalog = (self.planner.tool_catalog or []) + added
        cats = getattr(self.planner, "_tool_category", None)
        if isinstance(cats, dict):
            for t in added:
                cats.setdefault(t.name, t.category)
        logger.info("[agent] capability tools added mid-run: %s", ", ".join(sorted(names)))

    def _run_agent_ids(self) -> list:
        """Ids of the agents this run executes against (its working set).

        Auto resolves to the user's accessible agents, so this is the scope for
        MCP tools too: an unattached report has no agents of its own.
        """
        return [str(ds.id) for ds in (self.data_sources or []) if getattr(ds, "id", None)]

    # The model-facing MCP surface. execute_mcp stays the one execution path
    # but is never offered: tools are native (mcp__...), and the ones past
    # tools_max are reached with search_tools + call_tool, offered only then.
    _MCP_GATEWAY_TOOLS = ("execute_mcp", "search_tools", "call_tool")

    # False when this run does not offer MCP tools (filtered out upstream, or
    # switched off): dispatch then refuses execute_mcp, the path every MCP
    # call takes, whatever name the model used.
    _mcp_offered: bool = True

    async def _register_native_mcp_tools(self, *, rebuild: bool = False) -> None:
        """Register the run's MCP / custom-API tools, capped by ``tools_max``.

        Runs in the async post-init phase (``__init__`` is sync and has no DB
        access), after every filter that narrows the catalog. Those filters
        know only ``execute_mcp``: when one removed it (a shared-artifact
        viewer chat, a sub-agent profile without MCP, a permission filter),
        no MCP tool is registered under any name.
        """
        from app.ai.tools.mcp_tool_registry import build_mcp_tool_catalog

        # A rebuild (_refresh_native_mcp_tools) drops the previous build's
        # native tools first, and reuses the gateway descriptors the first
        # build took out of the catalog.
        previous = set(getattr(self, "_native_mcp_names", None) or ())
        # What a failed rebuild puts back (see the except below).
        kept = (
            self.planner.tool_catalog, getattr(self, "_native_mcp_routing", None), previous,
            getattr(self, "_deferred_mcp_tools", None), getattr(self, "_mcp_agent_key", None),
        )
        self._native_mcp_routing = {}
        self._native_mcp_names = set()
        self._deferred_mcp_tools = []
        catalog_tools = [t for t in (self.planner.tool_catalog or []) if t.name not in previous]
        gateway = {t.name: t for t in catalog_tools if t.name in self._MCP_GATEWAY_TOOLS}
        if getattr(self, "_mcp_gateway_tools", None) is None:
            self._mcp_gateway_tools = dict(gateway)
        else:
            gateway = {**self._mcp_gateway_tools, **gateway}
        self._mcp_agent_key = tuple(sorted(self._run_agent_ids()))
        self.planner.tool_catalog = [t for t in catalog_tools if t.name not in self._MCP_GATEWAY_TOOLS]
        try:
            mcp_on = getattr(self.organization_settings.get_config("enable_mcp_tools"), "value", True)
        except Exception:
            mcp_on = True
        offered = (
            self.report is not None
            and "execute_mcp" in gateway
            and "execute_mcp" not in self._disabled_tools
            and mcp_on is not False
        )
        self._mcp_offered = offered
        if not offered:
            self._set_mcp_context({})
            return
        base_catalog = self.planner.tool_catalog
        try:
            user = self.user if hasattr(self, "user") else None
            catalog = await build_mcp_tool_catalog(
                self.db,
                self.report,
                user or getattr(self.head_completion, "user", None),
                organization_settings=self.organization_settings,
                data_source_ids=self._run_agent_ids(),
            )
            if catalog.failed:
                raise RuntimeError("MCP tool catalog could not be built")
            existing = {t.name for t in base_catalog}
            added = [ToolDescriptor(**d) for d in catalog.native if d["name"] not in existing]
        except Exception as e:
            if rebuild:
                # The run already has a working catalog: one failed rebuild
                # (the new agent's server timing out) must not take the other
                # agents' tools away. Keep it, and the old agent key, so the
                # next working-set change tries again.
                logger.warning("[agent] MCP tool rebuild failed, keeping the current tools: %s", e)
                (self.planner.tool_catalog, self._native_mcp_routing, self._native_mcp_names,
                 self._deferred_mcp_tools, self._mcp_agent_key) = kept
                self._mcp_context_changed = False
                return
            # Tools unknown, not absent: keep the gateway, which <mcp_tools>
            # (connection ids, and schemas when they fit) is enough to call.
            logger.warning("[agent] MCP tool registration failed, offering execute_mcp: %s", e)
            self.planner.tool_catalog = base_catalog + [gateway["execute_mcp"]]
            self._set_mcp_context(None, gateway=True)
            return
        if catalog.deferred:
            added += [gateway[n] for n in ("search_tools", "call_tool") if n in gateway]
        self.planner.tool_catalog = base_catalog + added
        self._native_mcp_routing = catalog.routing
        self._native_mcp_names = {d["name"] for d in catalog.native}
        self._deferred_mcp_tools = catalog.deferred
        self._set_mcp_context(catalog.context_view())
        if catalog.native or catalog.deferred:
            logger.info("[agent] MCP tools: %d native, %d behind search_tools",
                        len(catalog.native), len(catalog.deferred))

    async def _refresh_native_mcp_tools(self) -> None:
        """Rebuild the MCP tools when the run's agents changed mid-run.

        An agent attached to the report during the run (create_agent) joins
        ``self.data_sources`` through ``_ensure_clients_for_attached``;
        without a rebuild its MCP tools were never offered, though its schema
        was. Only rebuilds when the working
        set differs from the one the catalog was built for, so the tool list
        (the first prompt-cache breakpoint) stays stable otherwise.
        """
        if getattr(self, "_mcp_agent_key", None) is None:
            return  # never registered (no report / not reached yet)
        if tuple(sorted(self._run_agent_ids())) == self._mcp_agent_key:
            return
        before = len(self._native_mcp_names or ()), len(self._deferred_mcp_tools or ())
        await self._register_native_mcp_tools(rebuild=True)
        self._apply_builtin_tool_deferral()
        self._mlog(
            f"mcp tools rebuilt for mid-run agents: native {before[0]}->{len(self._native_mcp_names)}, "
            f"deferred {before[1]}->{len(self._deferred_mcp_tools)}"
        )

    def _deferral_scope(self) -> dict:
        """The run facts deferral depends on (org setting, mode and kind of run).

        The org setting is read once per run and kept, so the tool list stays
        the same for every step of a run even if an admin flips it meanwhile.
        """
        from app.ai.tools.deferred_tools import builtin_deferral_enabled, is_automated_turn
        from app.services.conversation_surface import is_app_conversation
        enabled = getattr(self, "_builtin_deferral_enabled", None)
        if enabled is None:
            enabled = builtin_deferral_enabled(getattr(self, "organization_settings", None))
            self._builtin_deferral_enabled = enabled
        return dict(
            enabled=enabled,
            automated=is_automated_turn(self.head_completion),
            sub_agent=bool(self._is_sub_agent),
            app_conversation=is_app_conversation(getattr(self, "platform_context", None)),
        )

    def _context_shaping(self, names):
        """The run's context profile applied to these tool names: which are
        searchable, conditional or off (app.ai.context_profiles.shape_tools)."""
        from app.ai.context_profiles import REGULAR, Shaping, shape_tools
        scope = self._deferral_scope()
        try:
            return shape_tools(
                names,
                profile=getattr(self, "_context_profile", None) or REGULAR,
                mode=self.mode,
                overrides=getattr(self, "_context_overrides", None) or {},
                legacy_defer_enabled=scope["enabled"],
                automated=scope["automated"],
                sub_agent=scope["sub_agent"],
                app_conversation=scope["app_conversation"],
            )
        except Exception:
            logger.warning("[agent] context profile shaping failed; sending every tool", exc_info=True)
            return Shaping(profile=REGULAR)

    def _authoring_guide_due(self, tool_name: str) -> bool:
        """An artifact build or edit in compact/slim while the system prompt
        carries only the artifact essentials: a failure loads the reference."""
        from app.ai.context_profiles import GUIDE_TOOLS, guide_on_failure
        return (
            tool_name in GUIDE_TOOLS
            and not getattr(self, "_authoring_guide_shown", False)
            and guide_on_failure(self._prompt_context_profile())
        )

    def _prompt_context_profile(self) -> str:
        """The profile the system prompt is rendered with. Sub-agents,
        knowledge mode and automated turns keep the regular prompt."""
        from app.ai.context_profiles import REGULAR
        from app.ai.tools.deferred_tools import is_automated_turn
        if self._is_sub_agent or self.mode in ("subagent", "knowledge"):
            return REGULAR
        if is_automated_turn(self.head_completion):
            return REGULAR
        return getattr(self, "_context_profile", None) or REGULAR

    def _apply_builtin_tool_deferral(self) -> None:
        """Mark the run's rarely used built-in tools deferred.

        Deferred tools stay in the catalog (every "is it offered?" check is
        unchanged) but leave the native tool list: the system prompt names
        them in <more_tools>, search_tools returns their schema and call_tool
        runs them. Two kinds:

        - always deferred for this mode and kind of run (scheduling, email...);
        - conditional (edit_artifact, read_query...): deferred while
          ``_unmet_conditional_tools`` says there is nothing for them to act
          on, native from the step that changes.

        See app.ai.tools.deferred_tools for what is deferred and why.
        """
        from app.ai.tools.deferred_tools import GATEWAY_TOOLS, mark_deferred

        catalog = list(self.planner.tool_catalog or [])
        names, conditional = frozenset(), frozenset()
        held = getattr(self, "_capability_tool_candidates", None) or []
        if isinstance(self.planner, PlannerV3):
            shaping = self._context_shaping([t.name for t in catalog + list(held)])
            names, conditional = shaping.deferred, shaping.conditional
        gateway = dict(getattr(self, "_mcp_gateway_tools", None) or {})
        gateway.update({t.name: t for t in catalog if t.name in GATEWAY_TOOLS})
        disabled = getattr(self, "_disabled_tools", None) or frozenset()
        available = {n for n in gateway if n not in disabled}
        if not all(g in available for g in GATEWAY_TOOLS):
            names, conditional = frozenset(), frozenset()
        unmet = set(getattr(self, "_unmet_conditional_tools", None) or ()) & conditional
        for t in catalog + list(held):
            try:
                t.conditional = t.name in conditional
            except Exception:
                continue
        count = mark_deferred(catalog, names | unmet, available)
        mark_deferred(held, names | unmet, available)
        if count:
            present = {t.name for t in catalog}
            catalog += [gateway[n] for n in GATEWAY_TOOLS if n not in present]
            self.planner.tool_catalog = catalog
            logger.info("[agent] built-in tools behind search_tools: %s",
                        ", ".join(sorted(t.name for t in catalog if getattr(t, "deferred", False))))

    async def _unmet_conditions(self, names) -> set:
        """Which of the conditional tools in ``names`` have nothing to act on
        in this conversation yet. Any failure counts as met: a tool is never
        hidden because a check could not run."""
        names = set(names or ())
        if not names:
            return set()
        from sqlalchemy import exists, select

        unmet: set = set()
        report_id = str(self.report.id) if getattr(self, "report", None) is not None else None
        try:
            if names & {"edit_artifact", "edit_doc"}:
                modes = set()
                if report_id:
                    from app.models.artifact import Artifact
                    rows = await self.db.execute(
                        select(Artifact.mode).where(Artifact.report_id == report_id,
                                                    Artifact.deleted_at.is_(None)).distinct())
                    modes = {m for (m,) in rows.all()}
                if "edit_artifact" in names and not (modes - {"doc"}):
                    unmet.add("edit_artifact")
                if "edit_doc" in names and "doc" not in modes:
                    unmet.add("edit_doc")
            if "edit_note" in names:
                found = False
                if report_id:
                    from app.models.note import Note
                    found = bool(await self.db.scalar(select(exists().where(
                        Note.report_id == report_id, Note.deleted_at.is_(None)))))
                if not found:
                    unmet.add("edit_note")
            if names & {"read_query", "run_query"}:
                found = False
                if report_id:
                    from app.models.visualization import Visualization
                    found = bool(await self.db.scalar(select(exists().where(
                        Visualization.report_id == report_id, Visualization.deleted_at.is_(None)))))
                if not found:
                    unmet |= names & {"read_query", "run_query"}
            if names & {"describe_entity", "search_saved_queries"}:
                # The run's agents: the report's own, or in auto mode every
                # agent the user can access, as describe_entity searches.
                agent_ids = self._run_agent_ids()
                found = False
                if agent_ids and self.organization is not None:
                    from app.core.entity_scope import offered_clause
                    from app.models.data_source import DataSource
                    from app.models.entity import Entity
                    user = getattr(self.head_completion, "user", None) if self.head_completion else None
                    found = bool(await self.db.scalar(select(exists().where(
                        Entity.organization_id == str(self.organization.id),
                        Entity.deleted_at.is_(None),
                        offered_clause(Entity, str(user.id) if user is not None else None),
                        Entity.data_sources.any(DataSource.id.in_(agent_ids)),
                    ))))
                if not found:
                    unmet |= names & {"describe_entity", "search_saved_queries"}
        except Exception:
            logger.warning("[agent] conditional tool check failed; offering them all", exc_info=True)
            return set()
        return unmet

    async def _init_conditional_tools(self) -> None:
        """Check the conditional tools once, before the first planner call."""
        names = frozenset()
        present = {t.name for t in (self.planner.tool_catalog or [])}
        if isinstance(self.planner, PlannerV3):
            names = self._context_shaping(present).conditional
        self._unmet_conditional_tools = await self._unmet_conditions(names & present)

    async def _refresh_conditional_tools(self) -> None:
        """A conditional tool joins the tool list the step its condition holds
        (create_artifact succeeded, so edit_artifact). Only checks while some
        are still waiting, and only those."""
        waiting = set(getattr(self, "_unmet_conditional_tools", None) or ())
        if not waiting:
            return
        lock = getattr(self, "_tool_db_lock", None)
        if lock is not None:
            async with lock:
                still = await self._unmet_conditions(waiting)
        else:
            still = await self._unmet_conditions(waiting)
        if still == waiting:
            return
        self._unmet_conditional_tools = still
        self._apply_builtin_tool_deferral()
        logger.info("[agent] conditional tools now native: %s", ", ".join(sorted(waiting - still)))

    def _deferred_builtin_tools(self) -> dict:
        """Name -> descriptor of the deferred built-in tools this run can call."""
        disabled = getattr(self, "_disabled_tools", None) or frozenset()
        planner = getattr(self, "planner", None)
        return {
            t.name: t for t in (getattr(planner, "tool_catalog", None) or [])
            if getattr(t, "deferred", False) and t.name not in disabled
        }

    def _deferred_builtin_entries(self) -> list:
        """What search_tools searches for the deferred built-ins."""
        return [
            {"name": t.name, "description": t.description or "", "summary": getattr(t, "summary", None),
             "input_schema": t.schema or {"type": "object", "properties": {}}}
            for t in sorted(self._deferred_builtin_tools().values(), key=lambda t: t.name)
        ]

    def _planner_brand_note(self) -> Optional[str]:
        """What the planner is told about branding: the organization's brand
        for new dashboards (when Settings → Branding applies it to them), and,
        for a user who holds update_branding, that the workspace's own look is
        that tool's business."""
        note = getattr(self, 'artifact_brand_note', None)
        try:
            catalog = getattr(getattr(self, 'planner', None), 'tool_catalog', None) or []
            if any(getattr(t, 'name', None) == 'update_branding' for t in catalog):
                from app.services.artifact_brand import workspace_branding_note
                note = (note or "") + workspace_branding_note(bool(note))
        except Exception:
            pass
        return note

    def _rewrite_deferred_builtin_action(self, tool_name: str, tool_input):
        """``call_tool(name=<deferred built-in>, arguments=...)`` -> that tool.

        From here on the call is the built-in itself: the persisted
        ToolExecution row, the UI card, permission and loop checks all see its
        real name. call_tool's own ``title`` is dropped, never copied into the
        arguments: for some tools ``title`` is real data (a scheduled task's
        name). Any other call_tool (an MCP name, an unknown one) passes
        through unchanged.
        """
        if tool_name != "call_tool" or not isinstance(tool_input, dict):
            return tool_name, tool_input
        target = tool_input.get("name")
        if not isinstance(target, str) or target not in self._deferred_builtin_tools():
            return tool_name, tool_input
        args = dict(tool_input.get("arguments") or {}) if isinstance(tool_input.get("arguments"), dict) else {}
        logger.info("[agent] call_tool -> deferred built-in %s", target)
        return target, args

    def _set_mcp_context(self, available, *, gateway: bool = False) -> None:
        """Point <mcp_tools> at what was registered; re-render on the next
        schema render when that changed it."""
        try:
            self._mcp_context_changed = self.context_hub.set_mcp_catalog(available, gateway=gateway)
        except Exception:
            self._mcp_context_changed = False
            logger.debug("[agent] could not apply the MCP catalog to the context", exc_info=True)

    def _rewrite_list_action(self, tool_name: str, tool_input):
        """Translate a native ``submit_<list>`` call into the submit_list gateway.

        Same contract as ``_rewrite_native_mcp_action``: the model sees one tool
        per list with the list's own schema (so the provider constrains decoding
        against it), execution runs on a single code path. Unknown names pass
        through and fail normal tool resolution.
        """
        routing = getattr(self, "_list_tool_routing", None)
        if not routing or not isinstance(tool_name, str):
            return tool_name, tool_input
        route = routing.get(tool_name)
        if not route:
            return tool_name, tool_input
        args = tool_input if isinstance(tool_input, dict) else {}
        from app.ai.llm.toolcall_args import UNPARSABLE_KEY
        if args.get(UNPARSABLE_KEY):
            # Broken JSON the parser could not salvage (e.g. cut off). Keep
            # the parser's marker so the tool runner reports the real error
            # and applies its attempt cap. Defaulting records to [] here hid
            # both: the model was told "records: [] should be non-empty" and
            # looped on a call it never made.
            logger.info("[agent] list tool %s -> submit_list(%s): unparsable arguments", tool_name, route["list_id"])
            return "submit_list", {**args, "list_id": route["list_id"]}
        records = args.get("records")
        rewritten = {"list_id": route["list_id"], "records": records if isinstance(records, list) else []}
        logger.info("[agent] list tool %s -> submit_list(%s)", tool_name, route["list_id"])
        return "submit_list", rewritten

    async def _register_list_tools(self, *, refresh: bool = False) -> None:
        """Append one planner tool per Agent List on the report's agents.

        ``refresh=True`` (after create_list / edit_list) drops the list tools
        registered earlier in this run and rebuilds them from the database, so
        a list created or re-shaped mid-run is callable with its new schema.
        """
        from app.ai.tools.list_tool_registry import build_list_tools

        stale = set((getattr(self, "_list_tool_routing", None) or {}).keys()) if refresh else set()
        if stale:
            self.planner.tool_catalog = [t for t in (self.planner.tool_catalog or []) if t.name not in stale]
        self._list_tool_routing = {}
        if not self.report or "submit_list" in self._disabled_tools:
            return
        # A child's profile is applied before this point (_bind_sub_agent) and
        # the dispatch check runs on the rewritten gateway name: only offer the
        # submit_<slug> tools to a child whose profile holds submit_list, so the
        # catalog never advertises a call the loop would refuse.
        if self._is_sub_agent:
            allowed = getattr(self, "_sub_agent_allowed_tools", None)
            if allowed is not None and "submit_list" not in allowed:
                return
        try:
            user = getattr(self, "user", None) or (getattr(self.head_completion, "user", None) if self.head_completion else None)
            descriptors, routing = await build_list_tools(
                self.db, self.report, user, self.organization, platform_context=self.platform_context
            )
            if not descriptors:
                if stale:
                    logger.info("[agent] list tools refreshed: none remain")
                return
            existing = {t.name for t in (self.planner.tool_catalog or [])}
            added = [ToolDescriptor(**d) for d in descriptors if d["name"] not in existing]
            self.planner.tool_catalog = (self.planner.tool_catalog or []) + added
            self._list_tool_routing = {k: v for k, v in routing.items() if k not in existing}
            # plan_type derivation reads a name -> category map built at planner
            # construction; teach it the dynamic tools too.
            cats = getattr(self.planner, "_tool_category", None)
            if isinstance(cats, dict):
                for d in added:
                    cats.setdefault(d.name, d.category)
            logger.info("[agent] %s %d list tool(s): %s", "refreshed" if refresh else "registered",
                        len(added), ", ".join(d.name for d in added))
        except Exception as e:
            logger.warning("[agent] list tool registration skipped: %s", e)
            self._list_tool_routing = {}

    async def _refresh_browser_tool_catalog(self):
        from app.ai.tools.artifact_verification import is_browser_tool, refresh_browser_tool_catalog

        ctx = {"session_maker": self._session_maker, "organization": self.organization,
               "report": self.report,
               "user": getattr(self.head_completion, "user", None) if self.head_completion else None,
               "agent_execution_id": str(self.current_execution.id) if self.current_execution else None}
        candidates = self._browser_catalog_candidates
        allowed = getattr(self, "_sub_agent_allowed_tools", None) if self._is_sub_agent else None
        if allowed is not None:
            # Never advertise a browser tool the sub-agent dispatch check would refuse.
            candidates = [t for t in candidates if t.name in allowed]
        refreshed = await refresh_browser_tool_catalog(self.planner.tool_catalog, candidates, ctx)
        # This runs as a background task alongside the loop head, and the
        # policy check above awaits I/O. Apply only the browser decision to the
        # catalog as it is NOW: assigning the list derived from the snapshot
        # taken before the await overwrote changes made meanwhile (the MCP
        # tools rebuilt for an agent attached mid-run).
        browser = [t for t in refreshed if is_browser_tool(t.name)]
        self.planner.tool_catalog = [
            t for t in (self.planner.tool_catalog or []) if not is_browser_tool(t.name)
        ] + browser

    # How many callable MCP names an unknown-tool refusal lists.
    _UNKNOWN_TOOL_SUGGESTIONS = 25
    # How many near names an unknown-tool refusal lists.
    _UNKNOWN_TOOL_CLOSEST = 5

    def _offered_tool_names(self) -> list:
        """Names this run may call: the planner's catalog without switched-off
        tools or, for a sub-agent, tools outside its profile."""
        names = [getattr(t, "name", None) for t in (getattr(self.planner, "tool_catalog", None) or [])]
        names += sorted(getattr(self, "_native_mcp_names", None) or ())
        disabled = getattr(self, "_disabled_tools", None) or frozenset()
        allowed = getattr(self, "_sub_agent_allowed_tools", None) if getattr(self, "_is_sub_agent", False) else None
        return [
            n for n in dict.fromkeys(names)
            if n and n not in disabled and (
                allowed is None or n in allowed or (n.startswith("mcp__") and "execute_mcp" in allowed))
        ]

    def _repair_tool_name(self, tool_name, offered=None):
        """The offered tool a mangled name unambiguously means, else the name
        unchanged (it then fails resolution with suggestions). A name the
        registry knows is never rewritten: its own checks (switched off, plan
        type, sub-agent profile) decide."""
        if not isinstance(tool_name, str):
            return tool_name
        offered = self._offered_tool_names() if offered is None else list(offered)
        if tool_name in offered:
            return tool_name
        try:
            if self.registry.get_metadata(tool_name) is not None:
                return tool_name
        except Exception:
            pass
        resolution = resolve_tool_name(tool_name, offered)
        if resolution.name and resolution.name != tool_name:
            logger.warning("[agent] repaired tool name %r -> %s", tool_name, resolution.name)
            return resolution.name
        return tool_name

    def _unknown_tool_observation(self, tool_name: str) -> dict:
        """Refusal for a tool name the run does not have.

        For an ``mcp__`` name it lists the MCP tools this run can call (native
        names, plus ``call_tool`` when some sit behind ``search_tools``), so a
        stale name from an earlier run's history is corrected in one step.
        """
        name = str(tool_name)
        observation = {
            "summary": f"Unknown tool '{name}'",
            "error": {"code": "unknown_tool", "message": f"'{name}' is not a tool in this conversation"},
        }
        if not name.startswith("mcp__"):
            # Name the real tools it is closest to (several matching equally
            # are listed, never picked between), so the next step can call one.
            offered = self._offered_tool_names()
            ambiguous = resolve_tool_name(name, offered).candidates
            closest = ambiguous or closest_tool_names(name, offered, self._UNKNOWN_TOOL_CLOSEST)
            if closest:
                observation["closest_tools"] = closest
                observation["error"]["message"] += (
                    f". It matches several tools; call exactly one of: {', '.join(closest)}."
                    if ambiguous else
                    f". Did you mean: {', '.join(closest)}? Use the exact tool name."
                )
            return observation
        native = sorted(getattr(self, "_native_mcp_names", None) or ())
        deferred = bool(getattr(self, "_deferred_mcp_tools", None))
        # A connector's write actions are named mcp__<connection>__<action>,
        # its read tools are not (list_emails, search_email, ...). A model that
        # generalises the prefix (mcp__Outlook__search_email) is pointed at the
        # real tool by name instead of only at the MCP list.
        bare = name.rsplit("__", 1)[-1]
        offered = {t.name for t in (getattr(self.planner, "tool_catalog", None) or [])}
        if bare and bare in offered and not bare.startswith("mcp__"):
            observation["error"]["message"] += (
                f". '{bare}' is a built-in tool: call it as '{bare}' (with the connection's id), "
                "without the mcp__ prefix."
            )
            observation["suggested_tool"] = bare
            logger.warning("[agent] unknown tool %s → suggested %s", name, bare)
            return observation
        if native or deferred:
            shown = native[: self._UNKNOWN_TOOL_SUGGESTIONS]
            observation["available_mcp_tools"] = shown
            hint = f"Call one of these instead: {', '.join(shown)}." if shown else ""
            if deferred:
                hint = (hint + " More tools are reachable with search_tools, then call_tool.").strip()
            observation["error"]["message"] += f". {hint}"
        else:
            observation["error"]["message"] += ". No MCP or custom API tools are available in this conversation."
        logger.warning("[agent] unknown tool %s (native mcp tools: %d, deferred: %s)", name, len(native), deferred)
        return observation

    def _validate_tool_for_plan_type(self, tool_name: str, plan_type: str) -> bool:
        """Validate that tool is available for the chosen plan type.
        
        NOTE: We no longer enforce strict plan_type matching. The plan_type is a
        reasoning signal for the LLM, not a hard constraint. Strict validation
        was causing loops where the LLM couldn't call action tools during research.
        """
        metadata = self.registry.get_metadata(tool_name)
        if not metadata:
            return False
        
        # Always allow - plan_type is advisory, not enforced
        return True

    async def _handle_streaming_event(self, tool_name: str, event: dict, tool_input: dict = None, inv=None):
        """Handle real-time streaming events for widget/step management.

        Same rationale as _handle_tool_output: this method writes to several
        ORM tables (queries, steps, visualizations) on every progress event
        of every running tool. Doing those writes on the long-lived self.db
        is what produced the SQLite-N=10 cascade — one INSERT got the
        OperationalError "database is locked", the agent's session entered
        PendingRollback, and every subsequent self.db.* in the run failed.
        On Postgres the same pattern surfaces as a stale connection from
        an asyncio.wait_for cancellation, with identical cascade. We open
        a fresh short-lived session per call instead. ORM instances that
        outlive this call (inv.current_step, inv.current_visualization,
        inv.current_query) are kept around for downstream code that only
        reads `.id` off them — after the fresh session exits they are
        detached, but the PK columns remain readable.

        `inv` scopes the created query/step/visualization to ONE tool
        invocation so concurrent tool calls can't cross-attribute each
        other's objects. Callers that predate per-invocation state pass
        None and fall back to the agent-instance fields.
        """
        if inv is None:
            inv = _AgentStateProxy(self)
        event_type = event.get("type")
        payload = event.get("payload", {})

        if event_type != "tool.progress":
            return

        stage = payload.get("stage")
        # A liveness heartbeat (backgroundable tools, every 30 s) carries no
        # state to persist.
        if payload.get("heartbeat"):
            return

        # Skip the DB session entirely for events that don't write. This method
        # fires on *every* tool.progress event, but only a handful of stages
        # actually persist state. Opening a fresh pooled session + 3 .get()
        # queries for the (frequent) non-writing events was the dominant source
        # of QueuePool exhaustion under concurrency (30 of ~59 timeouts in the
        # 50-concurrent load test). Bail out before touching the pool.
        _DATA_TOOLS = ("create_widget", "create_data", "describe_entity", "write_csv")
        _DATA_WRITE_STAGES = (
            "data_model_type_determined", "column_added", "series_configured",
            "validating_code", "widget_creation_needed", "generated_code", "executing_code",
        )
        _writes_for_event = (
            (tool_name in _DATA_TOOLS and stage in _DATA_WRITE_STAGES)
            or (tool_name == "create_dashboard" and stage in ("init", "block.completed"))
        )
        if not _writes_for_event:
            return

        # IDs read from any pre-existing ORM references attached to a now-stale
        # session. They're plain strings/UUIDs, so this read can't trigger
        # lazy loading even if the original session has died.
        cur_step_id = inv.current_step_id
        cur_viz_id = str(inv.current_visualization.id) if getattr(inv, 'current_visualization', None) else None
        cur_query_id = str(inv.current_query.id) if getattr(inv, 'current_query', None) else None
        exec_id = str(self.current_execution.id) if getattr(self, 'current_execution', None) else None
        report_id = str(self.report_id) if self.report else None
        sys_completion_id = str(self.system_completion_id) if self.system_completion else None
        widget_id_for_artifact = str(inv.current_widget.id) if getattr(inv, 'current_widget', None) else None

        try:
            async with self._writes_session() as fresh_db:
                # Re-fetch what we actually need into the fresh session so
                # any subsequent update ops bind to a live conn. lazyload("*"):
                # only columns are read here, and a plain get() pulled each
                # row's eager graph (Report: widgets, steps, queries, ...) on
                # every data-writing progress event.
                async def _load(model, pk):
                    if not pk:
                        return None
                    return (await fresh_db.execute(
                        select(model).options(lazyload("*")).where(model.id == pk)
                    )).scalar_one_or_none()
                exec_obj = await _load(AgentExecution, exec_id)
                report_obj = await _load(Report, report_id)
                cur_step = await _load(Step, cur_step_id)

                if tool_name in ["create_widget", "create_data", "describe_entity", "write_csv"]:
                    if stage == "data_model_type_determined":
                        # Create Query, Step and Visualization early when we know the type
                        data_model_type = payload.get("data_model_type")
                        # Accept either payload.query_title (preferred) or tool_input.title/widget_title for backward-compat
                        query_title = (
                            (payload.get("query_title") if isinstance(payload, dict) else None)
                            or (tool_input and (tool_input.get("title") or tool_input.get("widget_title")))
                            or "Untitled Query"
                        )

                        if data_model_type and report_obj and not cur_step:
                            # Query (+ anchor widget), its default step and a draft
                            # visualization with only the type in view — one commit.
                            initial_data_model = {"type": data_model_type, "columns": [], "series": []}
                            inv.current_query, inv.current_step, inv.current_visualization = (
                                await self.project_manager.create_query_step_visualization(
                                    fresh_db, report_obj, query_title,
                                    initial_data_model=initial_data_model,
                                    viz_view={"type": data_model_type},
                                )
                            )
                            inv.current_step_id = str(inv.current_step.id)

                            # Emit early query/visualization creation events
                            try:
                                seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                await self._emit_sse_event(SSEEvent(
                                    event="query.created",
                                    completion_id=sys_completion_id,
                                    agent_execution_id=exec_id,
                                    seq=seq,
                                    data={
                                        "query_id": str(inv.current_query.id) if inv.current_query else None,
                                        "report_id": report_id,
                                        "title": query_title,
                                    }
                                ))
                            except Exception:
                                pass
                            try:
                                if inv.current_visualization:
                                    seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                    await self._emit_sse_event(SSEEvent(
                                        event="visualization.created",
                                        completion_id=sys_completion_id,
                                        agent_execution_id=exec_id,
                                        seq=seq,
                                        data={
                                            "visualization_id": str(inv.current_visualization.id),
                                            "query_id": str(inv.current_query.id) if inv.current_query else None,
                                            "report_id": report_id,
                                            "step_id": str(inv.current_step.id),
                                            "view": {"type": data_model_type},
                                        }
                                    ))
                            except Exception:
                                pass

                            # Emit artifact delta for step data_model.type
                            try:
                                seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                change = ArtifactChangeSchema(
                                    type="step",
                                    step_id=str(inv.current_step.id),
                                    partial=True,
                                    changed_fields=["data_model.type"],
                                    fields={"data_model": {"type": data_model_type}},
                                )
                                await self._emit_sse_event(SSEEvent(
                                    event="block.delta.artifact",
                                    completion_id=sys_completion_id,
                                    agent_execution_id=exec_id,
                                    seq=seq,
                                    data={"change": change.model_dump()}
                                ))
                            except Exception:
                                pass

                    elif stage == "column_added":
                        # Update current step's data model with new column
                        column = payload.get("column", {})
                        if cur_step and column:
                            # A NEW dict, as in series_configured below (only
                            # create_widget emits column_added): Step.data_model
                            # is a plain JSON column, so an in-place edit
                            # assigned back is not seen as a change.
                            current_data_model = dict(getattr(cur_step, "data_model", None) or {})
                            current_data_model["columns"] = list(current_data_model.get("columns") or [])
                            # Add column if not already present
                            if not any(col.get("generated_column_name") == column.get("generated_column_name")
                                     for col in current_data_model["columns"]):
                                current_data_model["columns"].append(column)
                                await self.project_manager.update_step_with_data_model(
                                    fresh_db, cur_step, current_data_model, refresh=False
                                )
                                # Emit artifact delta per column
                                try:
                                    seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                    change = ArtifactChangeSchema(
                                        type="step",
                                        step_id=str(cur_step.id),
                                        widget_id=widget_id_for_artifact,
                                        partial=True,
                                        changed_fields=["data_model.columns"],
                                        fields={"data_model": {"columns": [column]}},
                                    )
                                    await self._emit_sse_event(SSEEvent(
                                        event="block.delta.artifact",
                                        completion_id=sys_completion_id,
                                        agent_execution_id=exec_id,
                                        seq=seq,
                                        data={"change": change.model_dump()}
                                    ))
                                except Exception:
                                    pass

                    elif stage == "series_configured":
                        # Update current step's data model with series
                        series = payload.get("series", [])
                        if cur_step and series:
                            # Build a NEW dict: Step.data_model is a plain JSON
                            # column, so mutating the loaded dict in place and
                            # assigning it back is not seen as a change. The
                            # write was skipped, and in a single-writer run the
                            # tool's final data_model was then compared against
                            # the mutated dict and skipped too — the stored
                            # chart had no series, and chat channels sent no
                            # chart image.
                            current_data_model = dict(getattr(cur_step, "data_model", None) or {})
                            current_data_model["series"] = series
                            await self.project_manager.update_step_with_data_model(
                                fresh_db, cur_step, current_data_model, refresh=False
                            )
                            # Emit artifact delta for series update
                            try:
                                seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                change = ArtifactChangeSchema(
                                    type="step",
                                    step_id=str(cur_step.id),
                                    widget_id=widget_id_for_artifact,
                                    partial=True,
                                    changed_fields=["data_model.series"],
                                    fields={"data_model": {"series": series}},
                                )
                                await self._emit_sse_event(SSEEvent(
                                    event="block.delta.artifact",
                                    completion_id=sys_completion_id,
                                    agent_execution_id=exec_id,
                                    seq=seq,
                                    data={"change": change.model_dump()}
                                ))
                            except Exception:
                                pass
                    elif stage == "validating_code":
                        # If validation fails, mark the step as error with the validation message
                        try:
                            is_valid = payload.get("valid", None)
                            if is_valid is False and cur_step:
                                error_msg = payload.get("error") or "Validation failed"
                                await self.project_manager.update_step_status(
                                    fresh_db, cur_step, "error", status_reason=str(error_msg), refresh=False
                                )
                        except Exception:
                            pass

                    elif stage == "widget_creation_needed":
                        # Update step with final complete data_model
                        data_model = payload.get("data_model", {})
                        query_title = (tool_input and tool_input.get("widget_title")) or payload.get("widget_title") or "Untitled Query"

                        # If for some reason earlier streaming did not create query/step/visualization, create them now
                        if data_model and not cur_step and report_obj:
                            try:
                                inv.current_query, inv.current_step, inv.current_visualization = (
                                    await self.project_manager.create_query_step_visualization(
                                        fresh_db, report_obj, query_title,
                                        initial_data_model={"type": data_model.get("type"), "columns": [], "series": []},
                                        viz_view={"type": data_model.get("type")},
                                    )
                                )
                                inv.current_step_id = str(inv.current_step.id)
                                # Emit creation events
                                seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                await self._emit_sse_event(SSEEvent(event="query.created", completion_id=sys_completion_id, agent_execution_id=exec_id, seq=seq, data={"query_id": str(inv.current_query.id), "report_id": report_id, "title": query_title}))
                                if inv.current_visualization:
                                    seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                    await self._emit_sse_event(SSEEvent(event="visualization.created", completion_id=sys_completion_id, agent_execution_id=exec_id, seq=seq, data={"visualization_id": str(inv.current_visualization.id), "query_id": str(inv.current_query.id), "report_id": report_id, "step_id": str(inv.current_step.id), "view": {"type": data_model.get("type")}}))
                            except Exception:
                                pass
                elif tool_name == "create_data":
                    # Code-first path: create query/step/visualization early so outputs can be persisted
                    if stage in ["generated_code", "executing_code"]:
                        try:
                            query_title = (tool_input and (tool_input.get("title") or tool_input.get("widget_title"))) or "Untitled Query"
                            if not cur_step and report_obj:
                                # Query, default step and a draft table visualization — one commit.
                                inv.current_query, inv.current_step, inv.current_visualization = (
                                    await self.project_manager.create_query_step_visualization(
                                        fresh_db, report_obj, query_title,
                                        initial_data_model={"type": "table", "columns": [], "series": []},
                                        viz_view={"type": "table"},
                                    )
                                )
                                inv.current_step_id = str(inv.current_step.id)

                                # Emit creation events
                                try:
                                    seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                    await self._emit_sse_event(SSEEvent(
                                        event="query.created",
                                        completion_id=sys_completion_id,
                                        agent_execution_id=exec_id,
                                        seq=seq,
                                        data={
                                            "query_id": str(inv.current_query.id) if inv.current_query else None,
                                            "report_id": report_id,
                                            "title": query_title,
                                        }
                                    ))
                                except Exception:
                                    pass
                                try:
                                    if inv.current_visualization:
                                        seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                        await self._emit_sse_event(SSEEvent(
                                            event="visualization.created",
                                            completion_id=sys_completion_id,
                                            agent_execution_id=exec_id,
                                            seq=seq,
                                            data={
                                                "visualization_id": str(inv.current_visualization.id),
                                                "query_id": str(inv.current_query.id) if inv.current_query else None,
                                                "report_id": report_id,
                                                "step_id": str(inv.current_step.id),
                                                "view": {"type": "table"},
                                            }
                                        ))
                                except Exception:
                                    pass
                        except Exception:
                            pass

                elif tool_name == "create_dashboard":
                    # Stream-only handling: append blocks into active layout via ProjectManager
                    if stage == "init":
                        # Clear existing blocks before generating new dashboard layout
                        if report_obj:
                            await self.project_manager.clear_active_layout_blocks(
                                fresh_db, str(report_obj.id)
                            )
                    elif stage == "block.completed":
                        block = payload.get("block") or {}
                        if isinstance(block, dict) and report_obj:
                            try:
                                await self.project_manager.append_block_to_active_dashboard_layout(
                                    fresh_db, str(report_obj.id), block
                                )
                            except Exception:
                                pass
                    # No persistence outside layout service; finalization happens on tool end
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error handling streaming event {stage} for {tool_name}: {e}")
            # Don't re-raise; this is streaming and shouldn't break the main flow

    async def _record_failed_step_usage(self, tool_name, tool_input, tool_output, inv) -> None:
        """A failed create_data still says which tables and columns the agent
        reached for: record them as a failure (it weighs less than a success
        in table and column stats). Only when a query actually ran against the
        source; a code-generation error or a user stop used nothing. Same
        session routing as the success path: inline on the single writer
        (SQLite), else a background write drained before completion.finished."""
        try:
            if tool_name != "create_data" or not isinstance(tool_output, dict) or tool_output.get("success"):
                return
            queries = [str(q) for q in (tool_output.get("executed_queries") or []) if q]
            step_id = getattr(inv, "current_step_id", None)
            report_id = str(self.report_id) if self.report else None
            if not queries or not step_id or not report_id:
                return
            user_id = str(getattr(self.head_completion, 'user_id', None)) if (
                self.head_completion and getattr(self.head_completion, 'user_id', None)
            ) else None
            tbs = copy.deepcopy(tool_input.get("tables_by_source")) if isinstance(tool_input, dict) else None
            record = self._record_step_table_usage_bg(
                report_id, str(step_id), {}, tbs, user_id, executed_queries=queries, success=False,
                session_cm=self._writes_session if self._use_single_write_session() else None,
            )
            if self._use_single_write_session():
                await record
            else:
                self._schedule_bg_write("table_usage", record)
        except Exception:
            pass

    async def _record_step_table_usage(self, db, report_obj, step_obj, data_model, tables_by_source, user_id,
                                       executed_queries=None, success=None):
        """Record a finished step's table and column usage (data model,
        tables_by_source and the executed queries; the recorder dedupes per
        step and table). ``success`` overrides the step status — the failure
        path records before the step is marked. Best-effort, never raises."""
        try:
            await self.project_manager.emit_step_usage(
                db, report_obj, step_obj, data_model=data_model, tables_by_source=tables_by_source,
                executed_queries=executed_queries, success=success, user_id=user_id, user_role=None,
            )
        except Exception:
            pass

    async def _record_step_table_usage_bg(self, report_id, step_id, data_model, tables_by_source, user_id,
                                          executed_queries=None, success=None, session_cm=None):
        """Background variant on a short-lived session of its own (or the
        given session context, e.g. the single writer). The step's
        status/data were committed before this was scheduled."""
        if not report_id or not step_id:
            return
        async with (session_cm or self._session_maker)() as db:
            report_obj = (await db.execute(
                select(Report)
                .options(lazyload("*"), selectinload(Report.data_sources).options(lazyload("*")))
                .where(Report.id == report_id)
            )).unique().scalar_one_or_none()
            step_obj = (await db.execute(
                select(Step).options(lazyload("*")).where(Step.id == step_id)
            )).scalar_one_or_none()
            if report_obj is None or step_obj is None:
                return
            await self._record_step_table_usage(db, report_obj, step_obj, data_model, tables_by_source, user_id,
                                                executed_queries=executed_queries, success=success)

    async def _handle_tool_output(self, tool_name: str, tool_input: dict, observation: dict, tool_output: dict = None, inv=None):
        """Handle tool outputs and manage final state updates.

        Runs entirely in a SHORT-LIVED session opened from session_maker
        rather than the long-lived self.db. This was the dominant source
        of "I/O operation on closed file" → MissingGreenlet cascades:
        an asyncio.wait_for inside one of the project_manager helpers
        could cancel a greenlet on the long-lived connection mid-flight,
        closing its asyncpg transport. Every subsequent self.db.* in the
        same agent run then died. By scoping this whole block to a fresh
        session, a transport death here can't poison the rest of the run.

        `inv` carries the invocation's created query/step/visualization
        (see _handle_streaming_event); None falls back to agent fields.
        """
        if inv is None:
            inv = _AgentStateProxy(self)
        if not observation or _observation_failed(observation):
            await self._record_failed_step_usage(tool_name, tool_input, tool_output, inv)
            return  # Don't process failed tool executions

        # Only these tools have a state-finalization branch below. Read-only
        # tools previously opened a write session and hydrated Report's eager
        # relationship graph even though the method then performed no work.
        stateful_tool_names = {
            "create_widget", "create_data", "describe_entity", "write_csv",
            "inspect_data", "create_dashboard",
        }
        if tool_name not in stateful_tool_names:
            return

        # All ORM references that come into this method (inv.current_step,
        # inv.current_visualization, self.current_execution, self.report,
        # self.head_completion) are attached to self.db. We re-fetch by ID
        # inside the fresh session, then operate exclusively on the new
        # instances. Identity values (ids, user_id) are read off the old
        # instances first since those don't trip lazy-loading.
        step_id = inv.current_step_id
        viz_id = str(inv.current_visualization.id) if getattr(inv, 'current_visualization', None) else None
        exec_id = str(self.current_execution.id) if getattr(self, 'current_execution', None) else None
        report_id = str(self.report_id) if self.report else None
        sys_completion_id = str(self.system_completion_id) if self.system_completion else None
        head_user_id = str(getattr(self.head_completion, 'user_id', None)) if (
            self.head_completion and getattr(self.head_completion, 'user_id', None)
        ) else None

        try:
            async with self._writes_session() as fresh_db:
                # Re-fetch only the rows we'll need; cheaper than refreshing
                # every relationship and bounded to this method's scope.
                needs_usage_report = tool_name in {
                    "create_widget", "create_data", "describe_entity",
                    "write_csv", "inspect_data",
                }
                report_obj = None
                if needs_usage_report and report_id:
                    report_obj = (await fresh_db.execute(
                        select(Report)
                        .options(
                            lazyload("*"),
                            selectinload(Report.data_sources).options(lazyload("*")),
                        )
                        .where(Report.id == report_id)
                    )).unique().scalar_one_or_none()
                exec_obj = None
                if tool_name in {"create_widget", "create_data", "describe_entity", "write_csv"} and exec_id:
                    exec_obj = (await fresh_db.execute(
                        select(AgentExecution)
                        .options(lazyload("*"))
                        .where(AgentExecution.id == exec_id)
                    )).scalar_one_or_none()

                if tool_name in ["create_widget", "create_data", "describe_entity", "write_csv"]:
                    # Update current step with code and data using tool_output
                    if not tool_output:
                        return

                    code = tool_output.get("code", "")
                    widget_data = tool_output.get("widget_data", {}) or tool_output.get("data", {})
                    success = tool_output.get("success", False)
                    data_model_from_tool = tool_output.get("data_model") or {}
                    view_options_from_tool = tool_output.get("view_options") or {}

                    step_obj = None
                    if step_id:
                        step_obj = (await fresh_db.execute(
                            select(Step)
                            .options(lazyload("*"))
                            .where(Step.id == step_id)
                        )).scalar_one_or_none()

                    if step_obj and success and widget_data:
                        # If tool provided a minimal data_model (type/series), merge it into the step before deriving view
                        merged = None
                        try:
                            if isinstance(data_model_from_tool, dict) and data_model_from_tool:
                                existing_dm = (getattr(step_obj, "data_model", {}) or {}).copy()
                                merged = existing_dm.copy()
                                # Preserve existing type; only set if missing
                                if not merged.get("type") and data_model_from_tool.get("type"):
                                    merged["type"] = data_model_from_tool.get("type")
                                # Exception: create_data demotes an unresolvable
                                # single-value card to a table (no value column /
                                # no row selector). Adopt that so the step's
                                # data_model stays consistent with the view.
                                elif (
                                    data_model_from_tool.get("type") == "table"
                                    and merged.get("type") in ("count", "metric_card")
                                ):
                                    merged["type"] = "table"
                                # Merge series/grouping fields. `filters` MUST be
                                # included: it carries the default filter that
                                # narrows a melted/long KPI table to the asked-for
                                # row for single-value cards — dropping it makes
                                # count/metric_card render row 0 (the date/label).
                                for key in ("series", "group_by", "sort", "limit", "filters"):
                                    if data_model_from_tool.get(key) is not None:
                                        merged[key] = data_model_from_tool.get(key)
                        except Exception:
                            merged = None
                        # Data model, code, full data (not just preview), declared
                        # parameters (onto the Query, the stable identity) with the
                        # run's resolved values, and status — one commit. The UI
                        # fetches the step after tool.finished; this commit precedes it.
                        await self.project_manager.finalize_tool_step(
                            fresh_db, step_obj,
                            organization_id=self.organization.id if self.organization else None,
                            code=code,
                            data=widget_data,
                            data_model=merged,
                            parameters=tool_output.get("parameters"),
                            applied_params=tool_output.get("applied_params"),
                            source_files=tool_output.get("source_files"),
                            status="success",
                        )

                        # Table-usage analytics: the data model's tables, then every
                        # source table passed to create_data (`tables_by_source` covers
                        # joined tables the result columns omit). No UI event depends
                        # on these rows, so off single-writer they are recorded on a
                        # background session (drained before completion.finished)
                        # instead of adding their round trips to the tool's latency.
                        _tbs = None
                        if tool_name == "create_data" and isinstance(tool_input, dict):
                            _tbs = tool_input.get("tables_by_source") or None
                        _usage_data_model = getattr(step_obj, "data_model", {}) or {}
                        # Executed queries: the column-usage signal.
                        _usage_queries = [str(q) for q in (tool_output.get("executed_queries") or []) if q]
                        if self._use_single_write_session():
                            await self._record_step_table_usage(
                                fresh_db, report_obj, step_obj, _usage_data_model, _tbs, head_user_id,
                                executed_queries=_usage_queries, success=True,
                            )
                        else:
                            self._schedule_bg_write(
                                "table_usage",
                                self._record_step_table_usage_bg(
                                    report_id, str(step_obj.id), copy.deepcopy(_usage_data_model),
                                    copy.deepcopy(_tbs), head_user_id,
                                    executed_queries=_usage_queries, success=True,
                                ),
                            )

                        # Finalize visualization view.encoding and status
                        try:
                            dm = getattr(step_obj, "data_model", {}) or {}
                            viz_obj = None
                            if viz_id:
                                from app.models.visualization import Visualization as _Viz
                                viz_obj = (await fresh_db.execute(
                                    select(_Viz)
                                    .options(lazyload("*"))
                                    .where(_Viz.id == viz_id)
                                )).scalar_one_or_none()
                            if viz_obj:
                                # Prefer tool-provided view (ViewSchema v2) if available
                                view_from_tool = tool_output.get("view")
                                if isinstance(view_from_tool, dict) and view_from_tool.get("version") == "v2":
                                    # Use the new ViewSchema v2 format directly
                                    view = view_from_tool
                                else:
                                    # Legacy fallback: compute encoding from step.data_model.series
                                    enc = self.project_manager.derive_encoding_from_data_model(dm)
                                    view = {"type": dm.get("type")}
                                    if enc:
                                        view["encoding"] = enc
                                    # Merge any tool-provided view options (e.g., colors palette)
                                    try:
                                        if isinstance(view_options_from_tool, dict) and view_options_from_tool:
                                            current_options = (view.get("options") or {})
                                            merged_options = {**current_options, **view_options_from_tool}
                                            view["options"] = merged_options
                                    except Exception:
                                        pass
                                # View + status in one commit, before visualization.updated
                                # (the UI refetches on it).
                                await self.project_manager.finalize_visualization(fresh_db, viz_obj, view, "success")
                                # Emit visualization.updated
                                try:
                                    seq = await self.project_manager.next_seq(fresh_db, exec_obj)
                                    await self._emit_sse_event(SSEEvent(
                                        event="visualization.updated",
                                        completion_id=sys_completion_id,
                                        agent_execution_id=exec_id,
                                        seq=seq,
                                        data={
                                            "visualization_id": viz_id,
                                            "view": view,
                                            "status": "success",
                                        }
                                    ))
                                except Exception:
                                    pass
                                # Add created_visualization_ids to observation result for tool.finished
                                observation.setdefault("created_visualization_ids", [])
                                observation["created_visualization_ids"].append(viz_id)
                        except Exception:
                            pass

                        # Ensure observation carries ids for auditing/tracking
                        observation["step_id"] = step_id

                elif tool_name == "inspect_data":
                    # Track table usage for inspection
                    try:
                        if isinstance(tool_input, dict):
                            tbs = tool_input.get("tables_by_source")
                            if tbs:
                                await self.project_manager.emit_table_usage_from_tables_by_source(
                                    db=fresh_db,
                                    report=report_obj,
                                    step=None,
                                    tables_by_source=tbs,
                                    user_id=head_user_id,
                                    user_role=None,
                                    source_type="sql",
                                )
                    except Exception:
                        pass

                elif tool_name == "create_dashboard":
                    # Finalize: ensure observation has the latest active layout blocks
                    try:
                        if report_id:
                            blocks = await self.project_manager.get_active_dashboard_layout_blocks(
                                fresh_db, report_id
                            )
                            observation.setdefault("layout", {})
                            observation["layout"]["blocks"] = blocks
                    except Exception:
                        pass

                    # Optional: publish widgets per input (kept from previous behavior)
                    try:
                        widget_ids = []
                        use_all_widgets = True
                        if isinstance(tool_input, dict):
                            widget_ids = tool_input.get("widget_ids") or []
                            use_all_widgets = tool_input.get("use_all_widgets", True)

                        if widget_ids:
                            for wid in widget_ids:
                                w = (await fresh_db.execute(
                                    select(Widget)
                                    .options(lazyload("*"))
                                    .where(Widget.id == str(wid))
                                )).scalar_one_or_none()
                                if w and str(getattr(w, "report_id", "")) == report_id:
                                    w.status = "published"
                                    fresh_db.add(w)
                        elif use_all_widgets and report_id:
                            res = await fresh_db.execute(
                                select(Widget)
                                .options(lazyload("*"))
                                .where(Widget.report_id == report_id)
                            )
                            for w in res.scalars().all():
                                if w.status != "published":
                                    w.status = "published"
                                    fresh_db.add(w)
                        await fresh_db.commit()
                    except Exception:
                        pass
        except Exception as e:
            # Import logging if not already available
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error handling tool output for {tool_name}: {e}")
            # The fresh session is closed by the `async with` exit. self.db
            # was never touched in this block, so the agent's main loop can
            # continue on its own session without rollback ceremony.
