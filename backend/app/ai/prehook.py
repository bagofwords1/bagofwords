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

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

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
# about 0.35 and results the agent has to read or quote score about 0.7 and up.
STEP_CONTEXT_KEEP_AT = 0.4
# Results shorter than this are not worth a question: hiding them saves nothing.
MIN_RESULT_TOKENS = 150

# Instructions: an advertised smart instruction is loaded in full when the
# model is at least this sure it applies. Loading only adds context, so the
# bar is the same as for agents; the cap keeps a broad request from loading
# the whole catalog.
INSTRUCTION_KEEP_AT = 0.6
MAX_LOADED_INSTRUCTIONS = 6
MAX_INSTRUCTION_CANDIDATES = 30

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


@dataclass
class InstructionCandidate:
    id: str
    title: str
    description: str = ""
    tables: List[str] = field(default_factory=list)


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


def classify_results(
    candidates: List[ResultCandidate], answers: Dict[str, dict], *, during_turn: bool = False,
) -> List[Tuple[ResultCandidate, Optional[float], str]]:
    """``during_turn``: results of the turn in progress. They are never hidden,
    only shortened to their digest, since a later step may still refer to them
    by id and a wrong guess costs a re-read step."""
    out = []
    for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]):
        p = _probability(answers.get(f"ctx_{i}"))
        level = (level_for(p, keep_at=STEP_CONTEXT_KEEP_AT, hide_at=0.0) if during_turn else level_for(p))
        out.append((c, p, level))
    return out


def is_reread(tool_name: Optional[str]) -> bool:
    """A tool whose whole point is to read something again (``read_query``,
    ``read_file``…). Its result is never cleaned mid-turn, and a re-read right
    after a cleaning means that cleaning was wrong."""
    return str(tool_name or "").startswith("read_")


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

    Asks whether the agent has to *read the rows* again, not whether the work
    needs the result: a join needs both of its inputs, but only the code does.
    Asked the second way, a decision model answers about 50% for everything.
    The user's own wish ("don't keep them in context") is part of the question,
    because a decision model weighs only what it is asked, and the agent's own
    note ("I haven't kept the rows, now I'll join them") reads as still in use."""
    out = []
    for i, c in enumerate(candidates[:MAX_CONTEXT_RESULTS]):
        out.append({
            "type": "predicate",
            "name": f"ctx_{i}",
            "instructions": (
                "Does this result's full row data have to stay in the agent's context to finish "
                "the user request? A short summary with its columns, row count and id always stays"
                f"{', and code can load the saved data from that id' if c.loadable else ''}. "
                "Answer yes if the agent itself still has to read, quote, explain, summarize or "
                "compare the rows in its answer, or the user asked to keep them. Answer no if only "
                "code or a new query will use the data, or if the user asked not to keep it in "
                "context, even when they also want it joined or used later. "
                f"Result of {c.tool_name}: {_clip(c.title, 300)}"
            ),
        })
    return out


def build_step_state(prompt_text: str, done: Optional[List[str]] = None, note: Optional[str] = None) -> str:
    """What the decision model reads before a later step: the request, the
    steps taken so far in this run, and the agent's latest note to itself."""
    parts = [f"User request:\n{(prompt_text or '').strip()}"]
    steps = [s for s in (done or []) if s]
    if steps:
        parts.append("Steps taken so far in this run, oldest first:\n" + "\n".join(f"- {_clip(s, 200)}" for s in steps[-12:]))
    if note and note.strip():
        parts.append(f"The agent's latest note:\n{_clip(note, 600)}")
    return "\n\n".join(parts)[:_MAX_STATE_CHARS]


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
