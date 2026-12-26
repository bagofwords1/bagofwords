"""Pre-hook decisions: choices a decision model makes before the planner's first step.

A decision model (app.ai.llm.decisions) answers typed questions in about a
tenth of a second, so the choices below cost far less than a planner step:

- **agents**: which of the run's agents the request needs. The picked agents
  become the report's focus, exactly as ``set_report_agents`` would set it.
- **context**: which earlier tool results the new request still needs. The
  rest are shown at a lighter transcript tier (their digest, or an "elided,
  re-read if needed" stub); nothing is deleted.
- **instructions**: which smart instructions (load mode "intelligent") the
  request needs. They are advertised by title and the planner reads the ones
  it wants with ``read_instruction``, one step each; the ones the model is
  sure apply are loaded in full before the first step instead. Asked after
  the agents are chosen, since instructions are scoped to the agents in play.
- **saved query**: whether one of the focused agents' saved queries (catalog
  entities) answers the request. A confident match that is clearly ahead of
  the next best is run as the run's first tool call, ``describe_entity(should_create=True)``, through the
  normal planner path, so it is recorded, rendered and replayed like any call.

The model-routing decision already lives in app.ai.model_router; this module
only says when it runs without the admin choosing the decision method.

This module holds the pure parts: what to ask and how to read the answers.
``AgentV2._run_prehook_decisions`` gathers the candidates, makes the calls and
applies the results. Every decision is recorded as a ToolExecution with
``kind="decision"`` and ``trigger="prehook"``.

Any failure, refusal or low confidence changes nothing: the run continues
exactly as it does without a decision model.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

SETTING_KEY = "enable_prehook_decisions"
USAGE_SCOPE = "prehook.decision"

# Recorded on ToolExecution.kind / ToolExecution.trigger.
KIND_DECISION = "decision"
TRIGGER_PREHOOK = "prehook"   # before the turn's first step
TRIGGER_PRESTEP = "prestep"   # before a later step
TOOL_NAME = "decision"

DECISION_AGENTS = "pick_agents"
DECISION_CONTEXT = "trim_context"
DECISION_SAVED_QUERY = "saved_query"
DECISION_INSTRUCTIONS = "pick_instructions"
DECISION_CLEAR_INSTRUCTIONS = "clear_instructions"
DECISION_GUARD = "guard"

# ── actions: what a decision may do, and when ────────────────────────────
#
# Each decision is an *action* with one setting saying when it runs:
#   off   never
#   turn  once, before the turn's first step
#   step  before every step (the first one included)
# The settings are ordinary AI settings, so a harness can change them
# (app.ai.harness). ``allowed`` lists the values an action accepts: a saved
# query is only ever looked for at the start of a turn, since mid-turn the
# planner has ``describe_entity`` and knows better whether it still needs one.
WHEN_OFF = "off"
WHEN_TURN = "turn"
WHEN_STEP = "step"

ACTION_MODEL = "choose_model"
ACTION_AGENTS = "pick_agents"
ACTION_INSTRUCTIONS = "load_instructions"
ACTION_SAVED_QUERY = "saved_query"
ACTION_CONTEXT = "clean_context"
ACTION_GUARD = "guard"


@dataclass(frozen=True)
class ActionSpec:
    key: str
    setting: str
    default: str
    allowed: Tuple[str, ...] = (WHEN_OFF, WHEN_TURN, WHEN_STEP)


ACTIONS: Tuple[ActionSpec, ...] = (
    ActionSpec(ACTION_MODEL, "decision_choose_model", WHEN_TURN),
    ActionSpec(ACTION_AGENTS, "decision_pick_agents", WHEN_TURN),
    ActionSpec(ACTION_INSTRUCTIONS, "decision_load_instructions", WHEN_TURN),
    ActionSpec(ACTION_SAVED_QUERY, "decision_saved_query", WHEN_TURN, (WHEN_OFF, WHEN_TURN)),
    ActionSpec(ACTION_CONTEXT, "decision_clean_context", WHEN_TURN),
    # Off until someone writes a condition: there is nothing to check without one.
    ActionSpec(ACTION_GUARD, "decision_guard", WHEN_OFF),
)
ACTION_BY_KEY: Dict[str, ActionSpec] = {a.key: a for a in ACTIONS}

# The guard's condition, in plain words: the run continues while it holds.
GUARD_CONDITION_SETTING = "decision_guard_condition"
MAX_GUARD_CONDITION_CHARS = 500
# The run stops when the model is this sure, or surer, that the condition does
# NOT hold (probability of "holds" below the bar). Low on purpose: stopping a
# run is the one decision here that takes something away from the user.
GUARD_STOP_BELOW = 0.2

# Agents: an agent is focused when the model is at least this sure it is
# needed. At most MAX_FOCUSED_AGENTS are focused; more candidates than
# MAX_AGENT_CANDIDATES are not asked about (the roster still lists them).
AGENT_KEEP_AT = 0.6
MAX_FOCUSED_AGENTS = 3
MAX_AGENT_CANDIDATES = 24

# Context: an earlier result stays in full at CONTEXT_KEEP_AT or above, drops
# to its digest between the two, and to an elided stub below CONTEXT_HIDE_AT.
CONTEXT_KEEP_AT = 0.5
CONTEXT_HIDE_AT = 0.2
MAX_CONTEXT_RESULTS = 24
# During a turn a result is shortened below this and never hidden outright: its
# digest (columns, row count, id) always stays. The bar belongs to the wording
# of step_context_questions: on it, results only code still uses score up to
# about 0.38 and results the agent has to read or edit score about 0.46 and up.
STEP_CONTEXT_KEEP_AT = 0.4
# A result nothing can open or load again takes a surer no.
STEP_CONTEXT_KEEP_AT_ONLY_COPY = 0.3
# "Don't keep them in context": two answers, one about the request and one about
# the result. The request alone reads "drop the columns I don't need" as such an
# ask (up to 0.77), the result alone is too unsure of itself (0.35 and up when
# asked, up to 0.39 when not). Together they told ten phrasings apart, "drop the
# events but keep the organizations" included, on the two largest of five models
# tried; smaller ones missed one or two.
ASKED_OUT_AT = 0.6
ASKED_OUT_RESULT_AT = 0.35
# Results shorter than this are not worth a question: hiding them saves nothing.
MIN_RESULT_TOKENS = 150
# During a turn the bar is higher: a short table is often needed again for the
# final answer, and opening it again costs a whole step.
MIN_STEP_RESULT_TOKENS = 600
# Ends a result's short form. Without it a model made up the figures of a
# shortened table in its answer.
SHORT_FORM_NOTE = "(Shortened: its contents are not shown here. Open it again before you quote values from it.)"

# Instructions: an advertised smart instruction is loaded in full when the
# model is at least this sure it applies. Loading only adds context, so the
# bar is the same as for agents; the cap keeps a broad request from loading
# the whole catalog.
INSTRUCTION_KEEP_AT = 0.6
MAX_LOADED_INSTRUCTIONS = 6
MAX_INSTRUCTION_CANDIDATES = 30
# An instruction already read is cleared only below this. Low on purpose: a
# rule dropped by mistake gives a wrong number nobody notices, while one kept
# by mistake only costs its tokens. The bar belongs to read_instruction_questions.
INSTRUCTION_CLEAR_BELOW = 0.15
# During a run the decision model also sees the steps taken and what the agent
# said, and rules that apply score higher (0.53 at the lowest, against 0.20 at
# the start of a message), so more can go without risk to one that applies.
STEP_INSTRUCTION_CLEAR_BELOW = 0.25
MAX_READ_INSTRUCTIONS = 16

# Saved query: one yes/no per query ("would its result, unchanged, fully
# answer the request?"); the best must be at least SAVED_QUERY_ACT_AT.
SAVED_QUERY_ACT_AT = 0.8
# Asked as one yes/no per saved query, two similar queries can both score
# high: the best must beat the runner-up by this much, or none is run.
SAVED_QUERY_MARGIN = 0.15
# A decision call takes 64 questions by default (app.ai.llm.decisions). When
# everything a hook wants to ask fits under this, it is one call; otherwise
# the questions that depend on the agent pick go in a second one.
MAX_QUESTIONS_PER_CALL = 60
MAX_SAVED_QUERIES = 20

_MAX_STATE_CHARS = 6000
_MAX_DESCRIPTION_CHARS = 400
_MAX_STEP_STATE_CHARS = 9000
_MAX_STEP_REASONING_CHARS = 800
_MAX_SAVED_NOTES_CHARS = 1000
_MAX_TEXT_IN_REASON = 250
_MAX_REASONING_IN_REASON = 350
_MAX_INSTRUCTION_TEXT_CHARS = 3000

LEVEL_FULL = "full"
LEVEL_SUMMARY = "summary"
LEVEL_HIDDEN = "hidden"


@dataclass
class AgentCandidate:
    id: str
    name: str
    description: str = ""


@dataclass
class ResultCandidate:
    """One earlier tool result. ``part`` is the transcript's ToolResultPart."""
    key: str
    tool_name: str
    title: str
    tokens: int = 0
    part: Any = field(default=None, repr=False)
    # Generated code can load the saved rows again (load_step), so they need
    # not stay in the agent's context for a later step to use them.
    loadable: bool = False
    # Whether anything can bring the full result back (load_step, or reading
    # it again); without that a wrong clearing costs a new query.
    recoverable: bool = True
    # A table whose rows are stored under a step or query id.
    saved: bool = False
    # What sort of result it is (KINDS), for rules that only cover some.
    kind: str = "other"
    # What the agent said and reasoned when it made the call, and right after
    # it saw the result ("not in this file, next one").
    why: Optional[str] = None
    then: Optional[str] = None


@dataclass
class InstructionCandidate:
    id: str
    title: str
    description: str = ""
    tables: List[str] = field(default_factory=list)


@dataclass
class ReadInstruction:
    """An instruction in use that the request may not need: the agent read it,
    or a decision loaded it. ``parts`` are the agent's own copies that may be
    shortened (the transcript's ToolResultParts); ``unread`` are those the
    agent has not seen yet, shortened one step later."""
    id: str
    title: str
    text: str = ""
    why: Optional[str] = None
    parts: List[Any] = field(default_factory=list, repr=False)
    unread: List[Any] = field(default_factory=list, repr=False)


@dataclass
class SavedQueryCandidate:
    id: str
    title: str
    description: str = ""
    agent_names: List[str] = field(default_factory=list)
    columns: List[str] = field(default_factory=list)
    agent_ids: List[str] = field(default_factory=list)


def _clip(text: Optional[str], limit: int = _MAX_DESCRIPTION_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_state(prompt_text: str, recent_user_messages: Optional[List[str]] = None) -> str:
    """What the decision model reads: the new request, then the user's earlier
    messages (newest first) so a follow-up like "now by country" has a subject."""
    parts = [f"User request:\n{(prompt_text or '').strip()}"]
    earlier = [m.strip() for m in (recent_user_messages or []) if m and m.strip()]
    if earlier:
        parts.append("Earlier messages from the user, newest first:\n" + "\n".join(f"- {_clip(m, 300)}" for m in earlier[:5]))
    return "\n\n".join(parts)[:_MAX_STATE_CHARS]


def _probability(answer: Optional[dict]) -> Optional[float]:
    """Probability of "yes" for a predicate answer; None when refused or unreadable."""
    if not answer or answer.get("type") != "predicate":
        return None
    value = answer.get("probability")
    if value is None:
        value = answer.get("confidence")
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


# ── agents ───────────────────────────────────────────────────────────────

def agent_questions(candidates: List[AgentCandidate]) -> List[dict]:
    """One yes/no question per agent: several agents can be needed at once."""
    out = []
    for i, c in enumerate(candidates[:MAX_AGENT_CANDIDATES]):
        about = f" It covers: {_clip(c.description)}" if c.description else ""
        out.append({
            "type": "predicate",
            "name": f"agent_{i}",
            "instructions": f"Is the agent \"{c.name}\" needed to answer the user request?{about}",
        })
    return out


def select_agents(
    candidates: List[AgentCandidate], answers: Dict[str, dict],
    *, keep_at: float = AGENT_KEEP_AT, max_agents: int = MAX_FOCUSED_AGENTS,
) -> Tuple[List[Tuple[AgentCandidate, float]], List[Tuple[AgentCandidate, Optional[float]]]]:
    """``(picked, scored)``: the agents to focus, most likely first, and every
    asked candidate with its probability (None when the model gave none).

    Nothing is picked when the model was unsure about every agent, and nothing
    when it wanted all of them: focusing all agents narrows nothing.
    """
    scored = [(c, _probability(answers.get(f"agent_{i}")))
              for i, c in enumerate(candidates[:MAX_AGENT_CANDIDATES])]
    picked = sorted(((c, p) for c, p in scored if p is not None and p >= keep_at),
                    key=lambda cp: cp[1], reverse=True)[:max_agents]
    if len(picked) >= len(candidates):
        picked = []
    return picked, scored


# ── context ──────────────────────────────────────────────────────────────

def context_questions(candidates: List[ResultCandidate]) -> List[dict]:
    out = []
    for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]):
        out.append({
            "type": "predicate",
            "name": f"ctx_{i}",
            "instructions": (
                "Will answering the user request need this earlier result from the same "
                f"conversation? Result of {c.tool_name}: {_clip(c.title, 300)}"
            ),
        })
    return out


def level_for(probability: Optional[float], *, keep_at: float = CONTEXT_KEEP_AT,
              hide_at: float = CONTEXT_HIDE_AT) -> str:
    """Full, summary or hidden. An unanswered question keeps the result in full."""
    if probability is None or probability >= keep_at:
        return LEVEL_FULL
    return LEVEL_SUMMARY if probability >= hide_at else LEVEL_HIDDEN


# What a "clean context" rule can be limited to (app/ai/custom_decisions.py).
KIND_TABLES = "tables"              # query results
KIND_FILES = "files"                # what a file said
KIND_SEARCHES = "searches"          # searches, lists, lookups, web pages
KIND_INSTRUCTIONS = "instructions"  # instructions the agent read
KINDS = (KIND_TABLES, KIND_FILES, KIND_SEARCHES, KIND_INSTRUCTIONS)
_TABLE_TOOLS = frozenset({"create_data", "read_query", "inspect_data", "run_query"})
_LOOKUP_PREFIXES = ("search_", "list_", "grep_", "describe_", "web_", "get_")


def result_kind(tool_name: str, digest: str = "") -> str:
    """One of KINDS, or "other": only a rule about everything covers that."""
    if tool_name in _TABLE_TOOLS or "step_id: " in digest or "query_id: " in digest:
        return KIND_TABLES
    if tool_name.startswith(_LOOKUP_PREFIXES):
        return KIND_SEARCHES
    if tool_name in ("read_file", "read_excel_range", "read_excel_as_csv") or "file_id: " in digest:
        return KIND_FILES
    return "other"


def rule_covers(candidate_kind: str, kinds: Optional[Sequence[str]]) -> bool:
    """Whether a rule limited to ``kinds`` (none = everything) is about it."""
    return not kinds or candidate_kind in kinds


def rule_cleans(about_all: Optional[float], about_this: Optional[float], *, yes_at: float,
                this_at: float = ASKED_OUT_RESULT_AT, recoverable: bool = True) -> bool:
    """Whether a rule takes one result out of the context. Two answers: the
    rule's question as it stands, and whether it holds for this result. A rule
    about the request ("the user asked to drop it") needs both; one about the
    result itself ("already summarized") is settled by a sure second answer,
    which is also what a result nothing can bring back takes."""
    this = about_this or 0.0
    if this >= yes_at:
        return True
    return recoverable and (about_all or 0.0) >= yes_at and this >= this_at


def classify_results(
    candidates: List[ResultCandidate], answers: Dict[str, dict], *, during_turn: bool = False,
    only_asked_out: bool = False,
) -> List[Tuple[ResultCandidate, Optional[float], str]]:
    """``during_turn``: results of the turn in progress. They are never hidden,
    only shortened to their digest, since a later step may still refer to them
    by id and a wrong guess costs a re-read step. One the user asked not to
    keep is shortened whatever its score; ``only_asked_out`` shortens nothing
    else."""
    asked_out = asked_out_results(candidates, answers) if during_turn else set()
    out = []
    for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]):
        p = _probability(answers.get(f"ctx_{i}"))
        bar = STEP_CONTEXT_KEEP_AT if c.recoverable else STEP_CONTEXT_KEEP_AT_ONLY_COPY
        level = (level_for(p, keep_at=bar, hide_at=0.0) if during_turn else level_for(p))
        if c.key in asked_out:
            level = LEVEL_SUMMARY
        elif only_asked_out:
            level = LEVEL_FULL
        out.append((c, p, level))
    return out


def asked_out_results(candidates: List[ResultCandidate], answers: Dict[str, dict]) -> set:
    """Keys of the saved results the user asked not to keep in context."""
    asked = _probability(answers.get("asked_out"))
    if (asked or 0.0) < ASKED_OUT_AT:
        return set()  # this rule is about the request: a result alone never settles it
    return {c.key for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS])
            if c.saved and rule_cleans(asked, _probability(answers.get(f"out_{i}")), yes_at=ASKED_OUT_AT)}


# Arguments that only name or describe a call: the same thing opened under
# another title is still the same thing. ``interpreted_prompt`` is not one: it
# is all that tells "load the events" from "load the organizations" when both
# read the same table.
_COSMETIC_ARGS = frozenset({"title", "reason", "description"})
_TARGET_ARGS = frozenset({"id", "ids", "name_or_id", "path", "url", "uri"})


def call_key(tool_name: Optional[str], args: Any) -> str:
    """The same key means the same thing was opened the same way."""
    args = args if isinstance(args, dict) else {}
    kept = {k: v for k, v in args.items() if k not in _COSMETIC_ARGS and v is not None}
    # A call that has nothing but a title is told apart by it.
    return f"{tool_name}:{json.dumps(kept or args, sort_keys=True, default=str)}"


def call_targets(args: Any) -> List[str]:
    """The ids, paths and links a call opens."""
    out: List[str] = []
    for key, value in (args.items() if isinstance(args, dict) else ()):
        if key in _TARGET_ARGS or key.endswith(("_id", "_ids")):
            for v in value if isinstance(value, list) else [value]:
                if isinstance(v, str) and len(v) >= 4:
                    out.append(v)
    return out


def reopens(tool_name: Optional[str], args: Any, shortened: str) -> bool:
    """Whether a call opens again something whose result was shortened.
    ``shortened`` is that result's short form and its call's arguments, which
    hold every id it can be opened by. Only ``read_*`` tools read a result
    back: a step that loads, joins or edits by id is using it as intended."""
    if not str(tool_name or "").startswith("read_"):
        return False
    return any(target in shortened for target in call_targets(args))


# ── instructions ─────────────────────────────────────────────────────────

def instruction_questions(candidates: List[InstructionCandidate]) -> List[dict]:
    out = []
    for i, c in enumerate(candidates[:MAX_INSTRUCTION_CANDIDATES]):
        about = c.title or "(untitled)"
        if c.description:
            about += f": {_clip(c.description)}"
        if c.tables:
            about += f" Applies to tables: {', '.join(c.tables[:6])}."
        out.append({
            "type": "predicate",
            "name": f"instr_{i}",
            "instructions": f"Does answering the user request need this instruction? {about}",
        })
    return out


def select_instructions(
    candidates: List[InstructionCandidate], answers: Dict[str, dict],
    *, keep_at: float = INSTRUCTION_KEEP_AT, max_loaded: int = MAX_LOADED_INSTRUCTIONS,
) -> Tuple[List[Tuple[InstructionCandidate, float]], List[Tuple[InstructionCandidate, Optional[float]]]]:
    """``(picked, scored)``: the instructions to load in full, most likely
    first and at most ``max_loaded``, and every asked candidate with its
    probability. The ones not picked stay advertised, so the planner can still
    read them itself."""
    scored = [(c, _probability(answers.get(f"instr_{i}")))
              for i, c in enumerate(candidates[:MAX_INSTRUCTION_CANDIDATES])]
    picked = sorted(((c, p) for c, p in scored if p is not None and p >= keep_at),
                    key=lambda cp: cp[1], reverse=True)[:max_loaded]
    return picked, scored


def _instruction_gist(text: str) -> str:
    """An instruction's text for the question. A long one keeps its opening and
    the first words of every later line, so a rule near its end still counts."""
    text = (text or "").strip()
    if len(text) <= _MAX_INSTRUCTION_TEXT_CHARS:
        return text
    head = text[: _MAX_INSTRUCTION_TEXT_CHARS * 2 // 3]
    lines = [line.strip() for line in text[len(head):].splitlines() if line.strip()]
    room = _MAX_INSTRUCTION_TEXT_CHARS - len(head)
    each = max(20, min(120, room // max(1, len(lines)) - 3))
    return (head + "\n…\n" + "\n".join(line[:each] for line in lines))[:_MAX_INSTRUCTION_TEXT_CHARS]


def read_instruction_questions(reads: List[ReadInstruction]) -> List[dict]:
    """Does an instruction already read apply to this request? Asked with its
    text (its title often says little), and about what the request involves
    rather than whether it is needed: general rules, such as a time zone or a
    row cap, score far too low when asked as "is this needed"."""
    out = []
    for i, r in enumerate(reads[:MAX_READ_INSTRUCTIONS]):
        why = f" Why the agent read it: {r.why}" if r.why else ""
        out.append({
            "type": "predicate",
            "name": f"rule_{i}",
            "instructions": (
                "Does this instruction cover something the user request involves: its data, metrics, "
                "terms, dates, tools or the way the result is shown? "
                f"Instruction \"{r.title or '(untitled)'}\": {_instruction_gist(r.text)}{why}"
            ),
        })
    return out


def classify_read_instructions(
    reads: List[ReadInstruction], answers: Dict[str, dict], during_turn: bool = False,
) -> List[Tuple[ReadInstruction, Optional[float], bool]]:
    """(instruction, probability it applies, whether to clear it). An
    unanswered question clears nothing."""
    below = STEP_INSTRUCTION_CLEAR_BELOW if during_turn else INSTRUCTION_CLEAR_BELOW
    out = []
    for i, r in enumerate(reads[:MAX_READ_INSTRUCTIONS]):
        p = _probability(answers.get(f"rule_{i}"))
        out.append((r, p, p is not None and p < below))
    return out


# ── saved query ──────────────────────────────────────────────────────────

def saved_query_questions(candidates: List[SavedQueryCandidate]) -> List[dict]:
    """One yes/no per saved query: would its result, unchanged, fully answer
    the request? Asked this way the saved queries need no second, confirming
    call, and sit in the same call as every other question."""
    out = []
    for i, c in enumerate(candidates[:MAX_SAVED_QUERIES]):
        question = saved_query_check_question(c)
        question["name"] = f"sq_{i}"
        out.append(question)
    return out


def pick_saved_query(
    candidates: List[SavedQueryCandidate], answers: Dict[str, dict],
    *, agent_ids: Optional[List[str]] = None,
    act_at: float = SAVED_QUERY_ACT_AT, margin: float = SAVED_QUERY_MARGIN,
) -> Tuple[Optional[SavedQueryCandidate], Optional[float], List[dict]]:
    """``(pick, probability, options)`` from the per-query answers.

    ``agent_ids``: the agents in play once the agent pick is known. A saved
    query of none of them is dropped *before* choosing, so one that belongs to
    an agent the request does not need can neither win nor block the winner.
    ``pick`` is None unless the best is at least ``act_at`` and ahead of the
    runner-up by ``margin``. ``options`` is every scored query, best first."""
    allowed = set(agent_ids) if agent_ids else None
    scored = []
    for i, c in enumerate(candidates[:MAX_SAVED_QUERIES]):
        if allowed is not None and c.agent_ids and not (allowed & set(c.agent_ids)):
            continue
        p = _probability(answers.get(f"sq_{i}"))
        if p is not None:
            scored.append((c, p))
    scored.sort(key=lambda cp: cp[1], reverse=True)
    options = [{"value": c.title, "probability": p} for c, p in scored]
    if not scored:
        return None, None, options
    best, p = scored[0]
    runner_up = scored[1][1] if len(scored) > 1 else 0.0
    if p < act_at or (p - runner_up) < margin:
        return None, p, options
    return best, p, options


def answers_by_id(candidates: List[Any], answers: Dict[str, dict], prefix: str) -> Dict[str, float]:
    """{candidate id: probability} for answers named ``<prefix>_<index>``: how
    answers asked over one candidate list are carried to another (the
    instructions of every agent, re-read for the agents that were picked)."""
    out: Dict[str, float] = {}
    for i, c in enumerate(candidates):
        p = _probability(answers.get(f"{prefix}_{i}"))
        if p is not None:
            out[str(c.id)] = p
    return out


def answers_for(candidates: List[Any], by_id: Dict[str, float], prefix: str) -> Dict[str, dict]:
    """The inverse of answers_by_id, for a (possibly different) candidate list."""
    return {
        f"{prefix}_{i}": {"type": "predicate", "probability": by_id[str(c.id)]}
        for i, c in enumerate(candidates) if str(c.id) in by_id
    }


def saved_query_check_question(candidate: SavedQueryCandidate) -> dict:
    """The yes/no asked of one saved query."""
    about = candidate.title
    if candidate.description:
        about += f": {_clip(candidate.description)}"
    if candidate.columns:
        about += f" Columns: {', '.join(candidate.columns[:12])}."
    return {
        "type": "predicate",
        "name": "saved_query_check",
        "instructions": (
            "Would showing this saved query's result, unchanged, fully answer the user "
            f"request? Saved query: {about}"
        ),
    }


# ── guard: continue or stop ──────────────────────────────────────────────

def guard_question(condition: str) -> dict:
    return {
        "type": "predicate",
        "name": "guard",
        "instructions": (
            "Given the user request and what has happened so far, does this condition "
            f"hold? Condition: {_clip(condition, MAX_GUARD_CONDITION_CHARS)}"
        ),
    }


def guard_stops(answer: Optional[dict], *, below: float = GUARD_STOP_BELOW) -> Tuple[bool, Optional[float]]:
    """(stop, probability the condition holds). No answer never stops a run."""
    p = _probability(answer)
    return (p is not None and p < below), p


def step_context_questions(candidates: List["ResultCandidate"]) -> List[dict]:
    """As context_questions, for results of the turn in progress.

    Asks whether the agent has to *read* the result again, not whether the work
    needs it: a join needs both of its inputs, but only the code does. Asked the
    second way, a decision model answers about 50% for everything. "Now or
    later" is spelled out because an agent often reads something several steps
    before it uses it. What it said when it made the call (``why``) and right
    after it saw the result (``then``) are attached to the result: by the time
    of the question they are no longer the latest note."""
    out = []
    for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]):
        why = f" Why the agent made this call: {c.why}" if c.why else ""
        why += f" What the agent said after seeing it: {c.then}" if c.then else ""
        out.append({
            "type": "predicate",
            "name": f"ctx_{i}",
            "instructions": (
                "Does the agent have to see this result in full again, in this step or a later one, "
                "to finish the user request? A short summary with its size and id always stays"
                f"{', and code can load the saved data from that id' if c.loadable else ''}. "
                "Answer yes if the agent itself still has to read, quote, explain, summarize, compare "
                "or edit what is in it, or the user asked to keep it. Answer no if only code or a new "
                "query will use the data, if what it was read for is already done, if the agent found it "
                "does not hold what was needed, or if the user "
                "asked not to keep it in context, even when they also want it joined or used later. "
                f"Result of {c.tool_name}: {_clip(c.title, 300)}{why}"
            ),
        })
    return out


def asked_out_questions(candidates: List["ResultCandidate"]) -> List[dict]:
    """Whether the user asked not to keep results in context. Only about results
    whose data is saved: those can be loaded again, so the ask can be followed
    to the letter without losing anything."""
    per_result = [{
        "type": "predicate",
        "name": f"out_{i}",
        "instructions": (
            "Did the user ask not to keep this result in the context, or to drop, clear or forget it once "
            "it is loaded? A request about all the data that is loaded covers this result too. Answer no if "
            "the user did not mention it, or asked to keep this one. "
            f"Result: {c.tool_name}: {_clip(c.title, 300)}"
        ),
    } for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]) if c.saved]
    if not per_result:
        return []
    return [{
        "type": "predicate",
        "name": "asked_out",
        "instructions": (
            "Did the user ask not to keep loaded data in the context, or to drop, clear or forget results "
            "once they are loaded? Answer no if the user did not mention it or asked to keep them."
        ),
    }, *per_result]


def _without_code(reasoning: Optional[str]) -> str:
    """Reasoning without the code drafted in it. ``load_step("…")`` in a draft
    reads as the agent needing the data, when only that code does."""
    return re.sub(r"```.*?(?:```|$)", " ", reasoning or "", flags=re.S)


def call_reason(text: Optional[str], reasoning: Optional[str]) -> Optional[str]:
    """What the agent said, and the end of what it reasoned, right before a
    call. The end: that is where a reasoning model settles on what to do."""
    text = " ".join((text or "").split())
    reasoning = " ".join(_without_code(reasoning).split())
    if len(reasoning) > _MAX_REASONING_IN_REASON:
        reasoning = "…" + reasoning[-_MAX_REASONING_IN_REASON:]
    return " ".join(x for x in (_clip(text, _MAX_TEXT_IN_REASON) if text else "", reasoning) if x) or None


def build_step_state(prompt_text: str, done: Optional[List[str]] = None, note: Optional[str] = None,
                     reasoning: Optional[str] = None, saved_notes: Optional[str] = None) -> str:
    """What the decision model reads before a later step: the request, the
    steps taken so far in this run, the agent's latest note to itself, the end
    of its latest reasoning (when the model returns any), and the notes it saved."""
    parts = [f"User request:\n{(prompt_text or '').strip()[:_MAX_STATE_CHARS]}"]
    steps = [s for s in (done or []) if s]
    if steps:
        parts.append("Steps taken so far in this run, oldest first:\n" + "\n".join(f"- {_clip(s, 200)}" for s in steps[-12:]))
    if note and note.strip():
        parts.append(f"The agent's latest note:\n{_clip(note, 600)}")
    reasoning = _without_code(reasoning).strip()
    if reasoning:
        parts.append(f"The agent's latest reasoning:\n{reasoning[-_MAX_STEP_REASONING_CHARS:]}")
    if saved_notes and saved_notes.strip():
        parts.append(f"The agent's saved notes:\n{saved_notes.strip()[:_MAX_SAVED_NOTES_CHARS]}")
    return "\n\n".join(parts)[:_MAX_STEP_STATE_CHARS]


# ── settings ─────────────────────────────────────────────────────────────

def action_when(settings: Any, action: str) -> str:
    """When ``action`` runs under these settings: off, turn or step. An
    unreadable or unknown value is the action's default; a value the action
    does not accept (a saved query "every step") falls back to once a turn."""
    spec = ACTION_BY_KEY[action]
    value = None
    try:
        cfg = settings.get_config(spec.setting) if settings is not None else None
        value = getattr(cfg, "value", cfg) if cfg is not None else None
    except Exception:
        value = None
    if value not in (WHEN_OFF, WHEN_TURN, WHEN_STEP):
        return spec.default
    if value not in spec.allowed:
        return WHEN_TURN
    return value


def runs_before_turn(settings: Any, action: str) -> bool:
    """"Every step" includes the first one."""
    return action_when(settings, action) in (WHEN_TURN, WHEN_STEP)


def runs_before_step(settings: Any, action: str) -> bool:
    return action_when(settings, action) == WHEN_STEP


def guard_condition(settings: Any) -> str:
    try:
        cfg = settings.get_config(GUARD_CONDITION_SETTING) if settings is not None else None
        value = getattr(cfg, "value", cfg) if cfg is not None else None
    except Exception:
        value = None
    return value.strip()[:MAX_GUARD_CONDITION_CHARS] if isinstance(value, str) else ""


def prehook_enabled(settings: Any) -> bool:
    """The org switch (on by default). The pre-hook still needs a default
    decision model to exist; without one it never runs."""
    try:
        cfg = settings.get_config(SETTING_KEY) if settings is not None else None
    except Exception:
        return False
    if cfg is None:
        return True
    return bool(getattr(cfg, "value", cfg))
