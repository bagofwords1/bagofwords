"""Per-turn guard against re-running a call whose result the planner already has.

Some models re-issue a call they have already made — the same query three or
four times in one turn, or the same request reworded with a new title — and
each repeat costs a full tool execution (LLM code generation, a query, an
artifact build). The older breaker in ``agent_v2`` only catches *consecutive*,
*byte-identical* calls and only after the third one has run. This guard sits in
front of dispatch and closes the gaps:

* **Equivalent, not identical, arguments.** Arguments are compared after
  normalisation: cosmetic fields (``title``, ``reason``…) are dropped and prose
  fields (``prompt``, ``description``, ``question``…) are case-, quote-,
  whitespace- and trailing-punctuation-folded, so ``"Revenue by Genre."``
  reworded ``"revenue by genre"`` is the same call. Everything else (SQL, code,
  filter values, identifiers) is compared exactly but for whitespace:
  ``country = 'brazil'`` and ``country = 'Brazil'`` are different calls.
* **Same produced query.** A ``create_data`` call that generates the exact SQL
  an earlier call of this turn generated, shown as the same kind of view, is a
  repeat even when its prompt was worded differently (the request text is
  free-form; the query and its view are what came out). A dashboard that shows
  one query as a KPI, a bar chart, a table and a line chart is four widgets,
  not a loop.
* **Not only consecutive.** Occurrences are counted across the turn, and an
  ``A, B, A, B`` ping-pong between two calls is caught on its fourth step.

What counts is a *successful* call: a retry after a failure is never a repeat.
A successful call to a tool that changes what later calls read (parameters,
instructions, the report's agents, files, external systems via MCP…) starts a
fresh window, so re-running a query after its parameters changed still runs.

Escalation, per turn: the first intervention refuses the call (it is not
executed) and points the model at the result it already has; the next one
ends the turn with an honest message. ``create_data`` repeats found by their
query have already run when they are found, so they get a warning on the
result instead of a refusal, and count the same way.

The guard is model-agnostic and leaves well-behaved runs alone: a call has to
succeed ``REPEAT_BLOCK_AT - 1`` times with nothing changed in between before
an equivalent one is refused.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# The Nth equivalent successful call in one window is refused instead of run
# (the first is the call, the second gets the older "identical call" note).
REPEAT_BLOCK_AT = 3

# The Nth time a create_data call produces a query an earlier call of the turn
# already produced, its result carries a repeat warning.
SAME_QUERY_WARN_AT = 3

# Interventions (refusals or warnings) before the turn is ended. The first one
# leaves room to recover; a model that repeats again after it is looping.
STOP_AFTER_INTERVENTIONS = 2

# Polling and waiting are repeated by design; artifact edits and browser steps
# change the very thing they act on, so an identical request is not a repeat
# (both have their own budgets in agent_v2). Turn-ending tools need no guard.
EXEMPT_TOOLS = frozenset({
    "wait", "cancel_wait", "read_sub_agent", "message_sub_agent",
    "edit_artifact", "clarify", "finish_subtask",
})
EXEMPT_PREFIXES = ("browser_",)

# A successful call to one of these can change what other calls return, so it
# opens a new window for every call but its own (an identical repeat of the
# write itself is still counted).
STATE_CHANGING_TOOLS = frozenset({
    "add_parameter", "set_report_agents", "attach_file",
    "create_instruction", "edit_instruction", "create_memory", "edit_memory",
    "write_file", "write_csv", "delete_list_rows", "submit_list",
    "edit_artifact", "manage_artifact_resources", "artifact_settings",
    "execute_mcp", "call_tool", "edit_doc", "edit_note",
    "browser_act", "browser_navigate",
})

# Fields that label a call without changing what it does.
COSMETIC_ARGS = frozenset({
    "title", "reason", "rationale", "explanation", "reasoning", "thought", "thoughts",
})

# Free-form request text: its case, quotes and final punctuation carry no
# meaning for what the call does. Strings anywhere else are compared exactly
# (whitespace aside): in SQL, code, filter values and identifiers, case is data.
PROSE_ARGS = frozenset({
    "prompt", "interpreted_prompt", "user_prompt", "description", "question",
    "text", "message", "instruction", "instructions", "goal", "task", "request",
    "summary", "claim", "note", "label",
})

_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "`": "'", "׳": "'", "´": "'",
    "“": '"', "”": '"', "„": '"', "״": '"',
})
_WS = re.compile(r"\s+")


def _is_exempt(tool_name: str) -> bool:
    return tool_name in EXEMPT_TOOLS or tool_name.startswith(EXEMPT_PREFIXES)


def _norm_text(value: str) -> str:
    """Prose: case, quote style, spacing and final punctuation folded."""
    text = unicodedata.normalize("NFKC", value).translate(_QUOTES).casefold()
    return _WS.sub(" ", text).strip().rstrip(".;:!?").strip()


def _norm_exact(value: str) -> str:
    """Code, SQL, values, identifiers: only whitespace runs folded."""
    return _WS.sub(" ", value).strip()


def _normalize(value: Any, top_level: bool = False, prose: bool = False) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            if top_level and key in COSMETIC_ARGS:
                continue
            if str(key).startswith("_"):  # server-owned metadata, not model intent
                continue
            norm = _normalize(val, prose=str(key) in PROSE_ARGS)
            if norm in (None, "", [], {}):
                continue  # an omitted optional and an explicit empty are the same call
            out[str(key)] = norm
        return out
    if isinstance(value, (list, tuple)):
        return [_normalize(v, prose=prose) for v in value]
    if isinstance(value, str):
        return _norm_text(value) if prose else _norm_exact(value)
    return value


def _digest(payload: Any) -> str:
    try:
        raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        raw = str(payload)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


def call_key(tool_name: str, tool_input: Any) -> str:
    """What a call asks for, independent of labels and spelling noise."""
    return f"{tool_name}:{_digest(_normalize(tool_input or {}, top_level=True))}"


def _as_dict(value: Any) -> dict:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return value if isinstance(value, dict) else {}


def _view_kind(tool_input: Any, tool_output: dict) -> str:
    """The kind of view a create_data call produced: the rendered data model's
    type, else the requested visualization_type, else a table (the default)."""
    for candidate in (
        _as_dict(tool_output.get("data_model")).get("type"),
        _as_dict(tool_output.get("view")).get("type"),
        _as_dict(tool_input).get("visualization_type"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().casefold()
    return "table"


def produced_query_key(tool_name: str, tool_output: Any, tool_input: Any = None) -> Optional[str]:
    """For create_data: the queries the call actually ran (parameter values
    included), or its generated code when no query was captured, together
    with the kind of view it produced. None for other tools or when there is
    nothing to compare."""
    if tool_name != "create_data" or not isinstance(tool_output, dict):
        return None
    queries = tool_output.get("executed_queries")
    if isinstance(queries, list) and any(isinstance(q, str) and q.strip() for q in queries):
        basis = [_norm_exact(q) for q in queries if isinstance(q, str)]
    else:
        code = tool_output.get("code")
        if not isinstance(code, str) or not code.strip():
            return None
        basis = [_norm_exact(code)]
    return f"create_data#query:{_digest([basis, _view_kind(tool_input, tool_output)])}"


def _pointer(tool_name: str, tool_input: Any, observation: Any, tool_output: Any) -> str:
    """A short reference to an earlier result the model can find in context."""
    obs = observation if isinstance(observation, dict) else {}
    out = tool_output if isinstance(tool_output, dict) else {}
    args = tool_input if isinstance(tool_input, dict) else {}
    bits: List[str] = []
    title = args.get("title") or obs.get("title")
    if isinstance(title, str) and title.strip():
        bits.append(f"'{title.strip()[:80]}'")
    for key in ("query_id", "artifact_id", "step_id", "note_id"):
        val = obs.get(key) or out.get(key)
        if val:
            bits.append(f"{key}={val}")
            break
    if not bits:
        summary = obs.get("summary")
        if isinstance(summary, str) and summary.strip():
            bits.append(f"\"{summary.strip()[:120]}\"")
    return f"{tool_name} " + " ".join(bits) if bits else tool_name


@dataclass
class LoopGuard:
    """State for one agent turn. ``check`` runs before dispatch, ``record``
    after a call finished; both return what to put in the observation."""

    block_at: int = REPEAT_BLOCK_AT
    same_query_warn_at: int = SAME_QUERY_WARN_AT
    stop_after: int = STOP_AFTER_INTERVENTIONS
    is_sub_agent: bool = False
    interventions: int = 0
    _counts: Dict[str, int] = field(default_factory=dict)
    _first: Dict[str, str] = field(default_factory=dict)
    _sequence: List[str] = field(default_factory=list)
    _sub_agent_nudged: bool = False

    # ---- before dispatch -------------------------------------------------
    def check(self, tool_name: Optional[str], tool_input: Any) -> Optional[dict]:
        """A refusal observation when this call must not run, else None."""
        if not tool_name or _is_exempt(tool_name):
            return None
        key = call_key(tool_name, tool_input)
        prior = self._counts.get(key, 0)
        seq = self._sequence
        # A, B, A and now B again: both results are already in context.
        cycle_with = (
            seq[-1] if len(seq) >= 3 and seq[-2] == key and seq[-3] == seq[-1] and seq[-1] != key
            else None
        )
        if prior < self.block_at - 1 and cycle_with is None:
            return None
        earlier = self._first.get(key, tool_name)
        if cycle_with is not None and prior < self.block_at - 1:
            what = (
                f"This {tool_name} call and the one before it ({self._first.get(cycle_with, 'another call')}) "
                f"have now alternated twice with the same arguments and nothing changed in between"
            )
        else:
            what = (
                f"This {tool_name} call asks for the same thing as {prior} earlier successful call(s) "
                f"this turn (first: {earlier}), and nothing it depends on has changed since"
            )
        return self._intervene(
            tool_name,
            refusal_summary=(
                f"NOT EXECUTED. {what}. Its result is already in your context above — use it "
                "and continue with the next step. If you need something different, change the "
                "request itself (other tables, filters, columns or grouping), not just its wording or title."
            ),
            code="repeated_call_refused",
        )

    # ---- after a call finished ------------------------------------------
    def record(self, tool_name: Optional[str], tool_input: Any, observation: Any,
               tool_output: Any = None, failed: bool = False) -> Optional[dict]:
        """Count a finished call. Returns keys to merge into its observation
        (a repeat warning, or a terminal answer), or None."""
        if not tool_name or failed:
            return None
        key = call_key(tool_name, tool_input)
        if tool_name in STATE_CHANGING_TOOLS:
            own = self._counts.get(key, 0)
            self._counts = {key: own} if own else {}
            self._first = {k: v for k, v in self._first.items() if k == key}
            self._sequence = []
        if _is_exempt(tool_name):
            return None
        pointer = _pointer(tool_name, tool_input, observation, tool_output)
        self._counts[key] = self._counts.get(key, 0) + 1
        self._first.setdefault(key, pointer)
        self._sequence.append(key)

        qkey = produced_query_key(tool_name, tool_output, tool_input)
        if qkey is None:
            return None
        self._counts[qkey] = self._counts.get(qkey, 0) + 1
        self._first.setdefault(qkey, pointer)
        times = self._counts[qkey]
        if times < self.same_query_warn_at:
            return None
        return self._intervene(
            tool_name,
            warning=(
                f"REPEATED RESULT: this {tool_name} call produced exactly the same query and view as "
                f"{times - 1} earlier call(s) this turn (first: {self._first[qkey]}), so its result "
                "is the same. Rewording the request is not producing anything new. Use the result you "
                "already have, or state precisely what must differ (columns, grouping, filters) — "
                "another repeat will end the turn."
            ),
            code="repeated_result",
        )

    # ---- escalation ----------------------------------------------------------
    def _intervene(self, tool_name: str, *, code: str, refusal_summary: str = "",
                   warning: str = "") -> dict:
        self.interventions += 1
        if self.interventions < self.stop_after:
            if refusal_summary:
                return {"summary": refusal_summary,
                        "error": {"code": code, "message": refusal_summary}}
            return {"repeat_warning": warning}
        if self.is_sub_agent and not self._sub_agent_nudged:
            # A sub-agent's deliverable is its record: ending the turn would
            # leave this text as its summary. One chance to finish instead.
            self._sub_agent_nudged = True
            msg = (
                f"You keep repeating {tool_name} calls whose results you already have. Stop here and "
                "call finish_subtask NOW with what you have (outcome=partial if unsure)."
            )
            if refusal_summary:
                return {"summary": "NOT EXECUTED. " + msg,
                        "error": {"code": "finish_subtask_required", "message": msg}}
            return {"repeat_warning": msg}
        stop = {
            "analysis_complete": True,
            "final_answer": repeated_calls_final_answer(tool_name),
        }
        if refusal_summary:
            stop.update({
                "summary": f"NOT EXECUTED: {tool_name} repeated a call whose result was already available; turn ended.",
                "error": {"code": "repeated_call_stopped", "message": "repeated calls; turn ended"},
            })
        return stop


def repeated_calls_final_answer(tool_name: str) -> str:
    """User-facing close when the model kept repeating itself. It claims
    nothing beyond what the turn produced and tells the user how to go on."""
    return (
        f"I stopped here because I kept repeating the same step ({tool_name}) without getting anything "
        "new. The results I did produce in this turn are shown above. Ask me to continue, or tell me "
        "more precisely what you need, and I'll take a different approach."
    )
