"""Custom decisions: an organization's own yes/no checks on an agent run.

A custom decision is a question the decision model answers before a turn or
before each step, and what to do when the answer is yes: tell the agent (a
note in its context), block the run (a fixed final answer), or only record
it. They are asked alongside the built-in decisions (app/ai/prehook.py) and
recorded the same way, as one ``kind="decision"`` step per hook.

An organization's decisions apply to every conversation. A harness adds its
own, and may change what an organization decision does unless that decision
is locked (see harness_decision_service).

This module is the pure part: no database, no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.ai.prehook import WHEN_STEP, WHEN_TURN, _clip, _probability

DECISION_CUSTOM = "custom"

ACTION_TELL = "tell"
ACTION_BLOCK = "block"
ACTION_RECORD = "record"
ACTIONS = (ACTION_TELL, ACTION_BLOCK, ACTION_RECORD)
# What a harness may set on an organization decision it is allowed to change.
OVERRIDE_OFF = "off"
OVERRIDES = (OVERRIDE_OFF,) + ACTIONS

WHENS = (WHEN_TURN, WHEN_STEP)

# How sure the decision model must be for a "yes". A sensitive check acts on
# weaker evidence.
SENSITIVITY_LOW = "low"
SENSITIVITY_MEDIUM = "medium"
SENSITIVITY_HIGH = "high"
YES_AT = {SENSITIVITY_LOW: 0.9, SENSITIVITY_MEDIUM: 0.75, SENSITIVITY_HIGH: 0.6}

MAX_QUESTION_CHARS = 300
MAX_YES_WHEN_CHARS = 1000
MAX_NOTE_CHARS = 500
# Per organization, and per harness: they all ride in a decision call.
MAX_DECISIONS = 20

# What a decision may read beyond the request. Both are clipped: this goes
# into every call of the decision.
MAX_RESULT_CHARS = 8000
MAX_INSTRUCTION_CHARS = 12000
MAX_INSTRUCTION_ITEM_CHARS = 2000

DEFAULT_BLOCK_MESSAGE = "This request was stopped by a rule your organization set for this assistant."


@dataclass(frozen=True)
class CustomDecision:
    id: str
    question: str
    yes_when: str = ""
    when: str = WHEN_TURN
    sensitivity: str = SENSITIVITY_MEDIUM
    action: str = ACTION_RECORD
    note: str = ""
    reads_result: bool = False
    reads_instructions: bool = False
    source: str = "organization"   # "organization" | "harness"

    @property
    def yes_at(self) -> float:
        return YES_AT.get(self.sensitivity, YES_AT[SENSITIVITY_MEDIUM])


def resolve(organization: Iterable[CustomDecision], harness: Iterable[CustomDecision],
            overrides: Optional[Dict[str, str]] = None, locked: Iterable[str] = ()) -> List[CustomDecision]:
    """The decisions a run asks: the organization's (as the harness changed
    the ones it may change), then the harness's own. A locked decision ignores
    any override; "off" drops the decision for this harness."""
    from dataclasses import replace
    overrides = overrides or {}
    fixed = set(locked)
    out: List[CustomDecision] = []
    for d in organization:
        change = None if d.id in fixed else overrides.get(d.id)
        if change == OVERRIDE_OFF:
            continue
        out.append(replace(d, action=change) if change in ACTIONS else d)
    out.extend(harness)
    return out


def for_hook(decisions: Sequence[CustomDecision], loop_index: int) -> List[CustomDecision]:
    """Before the turn's first step every decision is asked ("every step"
    includes the first). Before a later step, only the per-step ones."""
    if loop_index <= 0:
        return list(decisions)
    return [d for d in decisions if d.when == WHEN_STEP]


def question(index: int, decision: CustomDecision) -> dict:
    text = _clip(decision.question, MAX_QUESTION_CHARS)
    if decision.yes_when.strip():
        text += f" Answer yes when: {_clip(decision.yes_when, MAX_YES_WHEN_CHARS)}"
    return {"type": "predicate", "name": f"custom_{index}", "instructions": text}


def reads_key(decision: CustomDecision, loop_index: int) -> Tuple[bool, bool]:
    """(reads the latest result, reads instructions). There is no result to
    read before the first step."""
    return (bool(decision.reads_result and loop_index > 0), bool(decision.reads_instructions))


def groups(decisions: Sequence[CustomDecision], loop_index: int) -> Dict[Tuple[bool, bool], List[Tuple[int, CustomDecision]]]:
    """Decisions that read the same things share one decision call."""
    out: Dict[Tuple[bool, bool], List[Tuple[int, CustomDecision]]] = {}
    for i, d in enumerate(decisions):
        out.setdefault(reads_key(d, loop_index), []).append((i, d))
    return out


def render_instructions(items: Iterable[Any]) -> str:
    """The instructions in play, as the decision model reads them: title and
    text, each clipped, the whole capped."""
    parts: List[str] = []
    used = 0
    for item in items or []:
        text = " ".join(str(getattr(item, "text", "") or "").split())
        if not text:
            continue
        title = str(getattr(item, "title", "") or "").strip()
        entry = (f"{title}: " if title else "") + text[:MAX_INSTRUCTION_ITEM_CHARS]
        if used + len(entry) > MAX_INSTRUCTION_CHARS:
            break
        parts.append(f"- {entry}")
        used += len(entry)
    return "\n".join(parts)


def build_state(base: str, *, result: str = "", instructions: str = "") -> str:
    """What the decision model reads for one group: the usual state, then the
    organization's instructions and the latest result when asked for."""
    parts = [base]
    if instructions:
        parts.append("The organization's instructions in play:\n" + instructions)
    if result:
        text = result if len(result) <= MAX_RESULT_CHARS else result[:MAX_RESULT_CHARS].rstrip() + "…"
        parts.append("The latest result the agent received:\n" + text)
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Outcome:
    decision: CustomDecision
    probability: Optional[float]

    @property
    def yes(self) -> bool:
        return self.probability is not None and self.probability >= self.decision.yes_at


def outcomes(decisions: Sequence[CustomDecision], answers: Dict[str, dict]) -> List[Outcome]:
    """One outcome per decision. A refused or missing answer is never a yes."""
    return [Outcome(d, _probability(answers.get(f"custom_{i}"))) for i, d in enumerate(decisions)]


def blocking(results: Sequence[Outcome]) -> Optional[Outcome]:
    """The first decision that blocks the run, if any."""
    return next((o for o in results if o.yes and o.decision.action == ACTION_BLOCK), None)


def block_message(outcome: Outcome) -> str:
    return outcome.decision.note.strip() or DEFAULT_BLOCK_MESSAGE


def update_notes(notes: Dict[str, dict], results: Sequence[Outcome]) -> bool:
    """Keep ``notes`` (decision id → what the agent is told) in step with the
    newest answers: a yes adds or refreshes the note, a no takes it away.
    Returns True when anything changed."""
    changed = False
    for o in results:
        if o.decision.action != ACTION_TELL or o.probability is None:
            continue
        if o.yes:
            entry = {"question": o.decision.question, "note": o.decision.note.strip(),
                     "probability": round(o.probability, 2)}
            if notes.get(o.decision.id) != entry:
                notes[o.decision.id] = entry
                changed = True
        elif notes.pop(o.decision.id, None) is not None:
            changed = True
    return changed


def render_notes(notes: Dict[str, dict]) -> Optional[str]:
    """The block the planner reads. It rides in a user-role message, so it
    states facts (a check and its answer) and quotes the organization's note;
    it gives no orders of its own."""
    if not notes:
        return None
    import html
    lines = ["<decision_checks>Checks this organization runs on every request answered yes for the following."]
    for entry in notes.values():
        line = f'  <check answer="yes" question="{html.escape(str(entry.get("question") or ""), quote=True)}">'
        note = str(entry.get("note") or "")
        lines.append(line + (f"Organization note: {html.escape(note)}" if note else "") + "</check>")
    lines.append("</decision_checks>")
    return "\n".join(lines)


def summary(results: Sequence[Outcome]) -> str:
    yes = [o for o in results if o.yes]
    if not yes:
        return f"{len(results)} check{'s' if len(results) != 1 else ''}: none matched"
    return f"{len(yes)} of {len(results)} matched: " + "; ".join(_clip(o.decision.question, 80) for o in yes)


def to_json(results: Sequence[Outcome], blocked: Optional[Outcome]) -> dict:
    return {
        "changed": any(o.yes and o.decision.action != ACTION_RECORD for o in results),
        "stopped": blocked is not None,
        "checks": [
            {
                "id": o.decision.id, "question": o.decision.question, "probability": o.probability,
                "yes": o.yes, "yes_at": o.decision.yes_at, "action": o.decision.action,
                "source": o.decision.source, "when": o.decision.when,
                "reads": ["prompt"] + (["result"] if o.decision.reads_result else [])
                         + (["instructions"] if o.decision.reads_instructions else []),
            }
            for o in results
        ],
    }
