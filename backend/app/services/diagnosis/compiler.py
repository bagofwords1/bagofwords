"""AST → SQLAlchemy clause over ``agent_executions``.

Rules that keep this fast and safe:

- Every predicate is a bound parameter. ``LIKE`` values are escaped; ``*``
  becomes ``%`` only after escaping. No ``text()``, no dynamic column names.
- Run fields resolve to columns on ``agent_executions`` (the rollup columns
  included) or, for display-joined names, to ``users`` / ``reports`` which the
  base query outer-joins by primary key.
- ``tool.*`` terms that sit in the same AND group compile to ONE correlated
  ``EXISTS`` on ``tool_executions`` — "runs with a failed create_data call". A
  tool term elsewhere (alone, under OR/NOT) gets its own EXISTS.
- Dates are interpreted in the caller's timezone (``tz_offset_minutes``,
  minutes to add to UTC) and compared against the UTC-naive ``created_at``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import String, and_, cast, exists, false, func, literal, not_, or_, select
from sqlalchemy.sql import ColumnElement

from app.models.agent_execution import AgentExecution as AE
from app.models.completion import Completion
from app.models.data_source import DataSource
from app.models.harness import Harness
from app.models.judge import JudgeQuestion, RunJudgeCheck
from app.models.llm_usage_record import LLMUsageRecord as LUR
from app.models.report import Report
from app.services.folder_monitoring import execution_links
assoc = execution_links()
from app.models.table_usage_event import TableUsageEvent as TUE
from app.models.tool_execution import ToolExecution as TE
from app.models.user import User
from app.services.diagnosis import fields as F
from app.services.diagnosis.constants import STALE_AFTER
from app.services.diagnosis.grammar import QueryError
from app.services.memory_privacy import MEMORY_TOOL_NAMES as _MEMORY_TOOLS


@dataclass
class CompileContext:
    now: datetime  # UTC naive
    tz_offset_minutes: int = 0
    # Who is asking. A term that reads run content (prompt text, report title,
    # tool arguments, results, errors, table names) never matches a run whose
    # content is private to someone else, so a search cannot probe it. None =
    # nobody's own runs: every private run is closed to content terms.
    viewer_id: Optional[str] = None
    # The chat's BOW source (bow_source_service), not the console search:
    # a bare id (uuid) searches the id columns, not prose; text searches skip
    # memory calls (private to their owner). The console keeps its behavior.
    chat_source: bool = False
    # tool.output terms whose text the BOW source already found in calls'
    # full results (decrypted and searched in the service; see
    # bow_source_service._search_full_results): term position -> call ids.
    # None (the console): tool.output searches the result summary only.
    output_matches: Optional[Dict[int, List[str]]] = None
    # Whether this reader may see the detail of a decision step
    # (app/core/decision_visibility.py). Without it tool.output never matches
    # one: a hit would tell what the hidden text says.
    decision_detail: bool = False
    # The agents a scoped reader manages (None = org-wide). agent: and folder:
    # find a run by a call's agent only within them: a call on any other agent
    # is not shown on the row (service.tried_agents_for_runs), so the search
    # must not confirm it either.
    scope_ids: Optional[List[str]] = None


# Fields whose value is run content rather than run metadata; see
# app/services/private_content.py for what stays visible.
CONTENT_RUN_FIELDS = frozenset({"report", "error"})
CONTENT_TOOL_FIELDS = frozenset({"tool.args", "tool.output", "tool.error", "table"})


def _content_visible(ctx: CompileContext):
    from app.services.private_content import visible_clause
    return visible_clause(ctx.viewer_id)


def _tool_rows_visible(ctx: CompileContext):
    """For conditions applied to ``tool_executions`` on their own: the call's
    run is one whose content the viewer may read."""
    from sqlalchemy.orm import aliased
    from app.services.private_content import hidden_clause
    run = aliased(AE)
    return TE.agent_execution_id.notin_(select(run.id).where(hidden_clause(ctx.viewer_id, run)).correlate(None))


def _reads_content(node: dict) -> bool:
    if node["t"] != "term":
        return False
    spec = F.resolve(node["field"])
    return spec is not None and spec.name in (CONTENT_RUN_FIELDS | CONTENT_TOOL_FIELDS)


def _group_reads_content(node: dict) -> bool:
    """Whether any leaf of an AND/OR group reads run content."""
    if node["t"] in ("and", "or"):
        return any(_group_reads_content(c) for c in node["c"])
    return _reads_content(node)


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _contains(col, s: str):
    return col.ilike("%" + _escape_like(s) + "%", escape="\\")


def _wild(col, s: str):
    return col.ilike(_escape_like(s).replace("*", "%"), escape="\\")


def _ci_eq(col, s: str):
    return func.lower(col) == s.lower()


# ---------------------------------------------------------------------------
# Column resolution
# ---------------------------------------------------------------------------

# Run field → (column, kind) where kind steers text semantics:
#   "exact"     case-sensitive equality (indexed columns with facet-fed values)
#   "ci"        case-insensitive equality
#   "contains"  substring (error messages)
_RUN_COLUMNS: Dict[str, Tuple[Any, str]] = {
    "judge.status": (AE.judge_status, "exact"),
    "user.reaction": (AE.user_reaction, "exact"),
    "judge.confidence": (AE.judge_response_score, "num"),
    "judge.instructions": (AE.judge_instructions_score, "num"),
    "judge.context": (AE.judge_context_score, "num"),
    "model": (AE.primary_model_id, "exact"),
    "provider": (AE.primary_provider, "exact"),
    "cost": (AE.total_cost_usd, "num"),
    "tokens": (AE.total_tokens, "num"),
    "tokens.in": (AE.prompt_tokens, "num"),
    "tokens.out": (AE.completion_tokens, "num"),
    "tokens.cache_read": (AE.cache_read_tokens, "num"),
    "duration": (AE.total_duration_ms, "num"),
    "thinking": (AE.thinking_ms, "num"),
    "first_token": (AE.first_token_ms, "num"),
    "tools": (AE.tool_count, "num"),
    "tools.failed": (AE.failed_tool_count, "num"),
    "outcome": (AE.outcome, "exact"),
    "tools.error": (AE.step_error_count, "num"),
    "tools.empty": (AE.step_empty_count, "num"),
    "turn": (AE.turn_index, "num"),
    "report_id": (AE.report_id, "exact"),
    "run_id": (AE.id, "exact"),
    "version": (AE.bow_version, "exact"),
    "created": (AE.created_at, "date"),
    "eval": (AE.is_eval_run, "bool"),
    "error": (AE.error_text, "contains"),
    "report": (Report.title, "ci"),
}

_TOOL_COLUMNS: Dict[str, Tuple[Any, str]] = {
    "tool": (TE.tool_name, "ci"),
    "tool.action": (TE.tool_action, "ci"),
    "tool.status": (TE.status, "enum"),
    "tool.outcome": (TE.outcome, "exact"),
    "tool.attempt": (TE.attempt_number, "num"),
    "tool.duration": (TE.duration_ms, "num"),
    "tool.error": (TE.error_message, "contains"),
    # Opt-in substring search over what the tool was asked and what it said.
    # The JSON column is compared as text so "tool.args:region" finds a
    # region anywhere in the call's arguments; never part of bare-word search.
    "tool.args": (cast(TE.arguments_json, String), "contains"),
    "tool.output": (TE.result_summary, "contains"),
    "call_id": (TE.id, "exact"),
    "step_id": (TE.created_step_id, "exact"),
    # Resolved in _tool_condition: the tables a call touched live in
    # table_usage_events, keyed by the step the call created.
    "table": (TUE.table_fqn, "table"),
}

# Sort keys the service accepts (name → column). ``created`` is the default.
SORT_COLUMNS: Dict[str, Any] = {
    "created": AE.created_at,
    "duration": AE.total_duration_ms,
    "tokens": AE.total_tokens,
    "cost": AE.total_cost_usd,
    "tools.failed": AE.failed_tool_count,
    "tools": AE.tool_count,
    "judge.confidence": AE.judge_response_score,
    "judge.instructions": AE.judge_instructions_score,
    "judge.context": AE.judge_context_score,
    "turn": AE.turn_index,
}


def _num(lit: dict) -> float:
    k = lit["kind"]
    if k == "number":
        return float(lit["n"])
    if k == "duration":
        return float(lit["ms"])
    if k == "money":
        return float(lit["usd"])
    raise QueryError(0, f"Expected a number, got {lit['raw']!r}")  # pragma: no cover


def _numeric_clause(col, op: str, values: List[dict]):
    if op == "eq":
        return col == _num(values[0])
    if op == "any":
        return col.in_([_num(v) for v in values])
    if op == "gt":
        return col > _num(values[0])
    if op == "gte":
        return col >= _num(values[0])
    if op == "lt":
        return col < _num(values[0])
    if op == "lte":
        return col <= _num(values[0])
    if op == "range":
        return col.between(_num(values[0]), _num(values[1]))
    raise QueryError(0, f"Unsupported operator {op}")  # pragma: no cover


def _date_bounds(lit: dict, ctx: CompileContext) -> Tuple[datetime, datetime]:
    """[start, end) in UTC-naive for a date literal, in the caller's timezone."""
    off = timedelta(minutes=ctx.tz_offset_minutes)
    local_now = ctx.now + off
    k = lit["kind"]
    if k == "date":
        if lit["gran"] == "day":
            y, m, d = (int(x) for x in lit["s"].split("-"))
            start = datetime(y, m, d)
            end = start + timedelta(days=1)
        else:
            y, m = (int(x) for x in lit["s"].split("-"))
            start = datetime(y, m, 1)
            end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 1)
        return start - off, end - off
    if k == "named":
        day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        if lit["s"] == "yesterday":
            day -= timedelta(days=1)
        return day - off, day + timedelta(days=1) - off
    if k == "reldate":
        delta = timedelta(days=-lit["n"]) if lit["unit"] == "d" else timedelta(hours=-lit["n"])
        return ctx.now - delta, ctx.now + timedelta(days=36500)
    raise QueryError(0, f"Expected a date, got {lit['raw']!r}")  # pragma: no cover


def _date_clause(col, op: str, values: List[dict], ctx: CompileContext):
    # A relative date is a point in time: "created:>-2d" means after that
    # instant, "created:-2d" means since it. Calendar dates are spans.
    if values[0]["kind"] == "reldate" and op != "range":
        point, _ = _date_bounds(values[0], ctx)
        if op in ("eq", "gte"):
            return col >= point
        if op == "gt":
            return col > point
        if op == "lt":
            return col < point
        return col <= point
    if op == "eq":
        lo, hi = _date_bounds(values[0], ctx)
        return and_(col >= lo, col < hi)
    if op == "range":
        lo, _ = _date_bounds(values[0], ctx)
        _, hi = _date_bounds(values[1], ctx)
        return and_(col >= lo, col < hi)
    lo, hi = _date_bounds(values[0], ctx)
    if op == "gt":
        return col >= hi
    if op == "gte":
        return col >= lo
    if op == "lt":
        return col < lo
    if op == "lte":
        return col < hi
    raise QueryError(0, f"Unsupported operator {op}")  # pragma: no cover


def _text_clause(col, kind: str, op: str, values: List[dict]):
    if op == "has":
        return col.isnot(None)
    if op == "wild":
        return _wild(col, values[0]["s"])
    if kind == "contains":
        parts = [_contains(col, v["s"]) for v in values]
        return parts[0] if len(parts) == 1 else or_(*parts)
    if kind == "exact":
        vals = [v["s"] for v in values]
        return col == vals[0] if len(vals) == 1 else col.in_(vals)
    # ci
    parts = [_ci_eq(col, v["s"]) for v in values]
    return parts[0] if len(parts) == 1 else or_(*parts)


# ---------------------------------------------------------------------------
# Run-field terms
# ---------------------------------------------------------------------------

def _status_values(values: List[dict]):
    out = []
    for v in values:
        s = v["s"]
        out.extend(["success", "completed"] if s == "success" else [s])
    return out


def stale_clause(ctx: CompileContext):
    """A run that is still ``in_progress`` past STALE_AFTER never finished."""
    return and_(AE.status == "in_progress", AE.created_at < ctx.now - STALE_AFTER)


def _run_status(values: List[dict], ctx: CompileContext):
    # ``in_progress`` and ``stale`` partition the in_progress rows, so the
    # status facet's counts add up to the matched total.
    plain = [s for s in _status_values(values) if s not in ("in_progress", "stale")]
    parts = []
    if plain:
        parts.append(AE.status.in_(plain))
    wanted = {v["s"] for v in values}
    if "in_progress" in wanted and "stale" in wanted:
        parts.append(AE.status == "in_progress")
    elif "stale" in wanted:
        parts.append(stale_clause(ctx))
    elif "in_progress" in wanted:
        parts.append(and_(AE.status == "in_progress", AE.created_at >= ctx.now - STALE_AFTER))
    return parts[0] if len(parts) == 1 else or_(*parts)


def _named(col, op: str, values: List[dict]):
    """A name column matching a text term (case-insensitive, ``*`` wildcards)."""
    if op == "wild":
        return _wild(col, values[0]["s"])
    return or_(*[_ci_eq(col, v["s"]) for v in values])


def _call_on_agent(agent_condition, ctx: CompileContext):
    """The run made a call on an agent ``agent_condition`` selects
    (``DataSource`` columns), by the agents each call records (agent_ids).

    The run's own attribution (folder_execution_agents) is written only from
    calls that succeeded and whose agent is certain, so a folder run whose MCP
    call failed, or could have been any of several agents', has none: agent:
    and folder: also read the calls themselves (the run list shows those
    agents as "tried").
    Correlated on the run, so it reads only the calls of the runs the query's
    window already admitted. For a scoped reader, only their own agents."""
    pattern = literal('%"') + DataSource.id + literal('"%')
    q = (select(TE.id).join(DataSource, cast(TE.agent_ids, String).like(pattern))
         .where(TE.agent_execution_id == AE.id, TE.agent_ids.isnot(None), agent_condition))
    if ctx.scope_ids is not None:
        q = q.where(DataSource.id.in_([str(i) for i in ctx.scope_ids]))
    return exists(q.correlate(AE))


def live_problem():
    """A judge's check that found a problem the second look did not reject."""
    return and_(RunJudgeCheck.issue.isnot(None),
                or_(RunJudgeCheck.verdict.is_(None), RunJudgeCheck.verdict == "confirmed"))


def _folder_tree(op: str, values: List[dict]):
    """The folders a folder: term names, with all of their subfolders."""
    from app.models.folder import Folder
    roots = select(Folder.id.label("id")).where(_named(Folder.name, op, values), Folder.deleted_at.is_(None))
    # Unnamed: each folder: term of a query gets a tree of its own, and two
    # CTEs of one name cannot share a statement.
    tree = roots.cte(recursive=True)
    return tree.union_all(select(Folder.id).where(Folder.parent_id == tree.c.id, Folder.deleted_at.is_(None)))


def _run_term(node: dict, ctx: CompileContext):
    field, op, values = node["field"], node["op"], node["values"]

    if field == "status":
        if op == "has":
            return AE.status.isnot(None)
        return _run_status(values, ctx)

    if field == "user":
        if op == "has":
            return AE.user_id.isnot(None)
        if op == "wild":
            s = values[0]["s"]
            return or_(_wild(User.name, s), _wild(User.email, s))
        parts = [or_(_ci_eq(User.name, v["s"]), _ci_eq(User.email, v["s"])) for v in values]
        return parts[0] if len(parts) == 1 else or_(*parts)

    if field == "agent":
        if op == "has":
            return AE.id.in_(select(assoc.c.execution_id))
        named = _named(DataSource.name, op, values)
        sub = select(assoc.c.execution_id).join(DataSource, DataSource.id == assoc.c.data_source_id).where(named)
        return or_(AE.id.in_(sub), _call_on_agent(DataSource.id.in_(select(DataSource.id).where(named)), ctx))

    if field == "folder":
        if op == "has":
            return AE.starting_folder_id.isnot(None)
        tree = _folder_tree(op, values)
        in_tree = select(tree.c.id)
        agents_in = select(DataSource.id).where(DataSource.folder_id.in_(in_tree))
        linked = select(assoc.c.execution_id).where(assoc.c.data_source_id.in_(agents_in))
        # IS NOT NULL first: a run that started in no folder is then false, not
        # unknown, so -folder: keeps it.
        started_in = and_(AE.starting_folder_id.isnot(None), AE.starting_folder_id.in_(in_tree))
        return or_(started_in, AE.id.in_(linked), _call_on_agent(DataSource.id.in_(agents_in), ctx))

    if field == "platform":
        if op == "has":
            return AE.platform.isnot(None)
        vals = [v["s"] for v in values]
        clause = AE.platform.in_(vals)
        if "web" in vals:
            clause = or_(clause, AE.platform.is_(None))
        return clause

    if field == "feedback":
        if op == "has":
            return and_(AE.feedback_direction.isnot(None), AE.feedback_direction != 0)
        parts = []
        for v in values:
            s = v["s"]
            if s == "positive":
                parts.append(AE.feedback_direction == 1)
            elif s == "negative":
                parts.append(AE.feedback_direction == -1)
            else:
                parts.append(or_(AE.feedback_direction == 0, AE.feedback_direction.is_(None)))
        return parts[0] if len(parts) == 1 else or_(*parts)

    if field == "harness":
        if op == "has":
            return AE.harness_id.isnot(None)
        return AE.harness_id.in_(select(Harness.id).where(Harness.organization_id == AE.organization_id,
                                                          _named(Harness.name, op, values)).correlate(AE))

    if field in ("judge.issue", "judge.cause", "judge.question"):
        found = [live_problem()]
        if field == "judge.cause":
            found.append(RunJudgeCheck.cause.isnot(None) if op == "has"
                         else RunJudgeCheck.cause.in_([v["s"] for v in values]))
        elif field == "judge.question":
            if not ctx.decision_detail:
                return false()   # the questions are for the people who write them
            asked = select(literal("custom:") + JudgeQuestion.id).where(
                JudgeQuestion.organization_id == AE.organization_id)
            if op != "has":
                asked = asked.where(_wild(JudgeQuestion.question, values[0]["s"]) if op == "wild"
                                    else or_(*[_contains(JudgeQuestion.question, v["s"]) for v in values]))
            found.append(RunJudgeCheck.check_key.in_(asked.correlate(AE)))
        elif op != "has":
            found.append(RunJudgeCheck.issue.in_([v["s"] for v in values]))
        match = exists(select(RunJudgeCheck.id).where(
            RunJudgeCheck.organization_id == AE.organization_id, RunJudgeCheck.agent_execution_id == AE.id,
            *found).correlate(AE))
        # Of a run private to someone else only its problems' names are shown.
        return and_(match, _content_visible(ctx)) if field == "judge.cause" else match

    if field == "completion_id":
        # The run's own completion is the reply; the Trace also shows the user
        # message it answered (the reply's parent). Either names the run.
        if op == "has":
            return AE.completion_id.isnot(None)
        vals = [v["s"] for v in values]
        replies = select(Completion.id).where(Completion.parent_id.in_(vals))
        return or_(AE.completion_id.in_(vals), AE.completion_id.in_(replies))

    if field == "llm":
        # Any model the run called, not just the planner's (``model:``).
        q = select(LUR.id).where(LUR.agent_execution_id == AE.id)
        if op != "has":
            q = q.where(_text_clause(LUR.model_id, "ci", op, values))
        return exists(q.correlate(AE))

    if field == "routed":
        # has:routed = the run has usage records, so whether it was routed is known.
        q = select(LUR.id).where(LUR.agent_execution_id == AE.id)
        if op == "has":
            return exists(q.correlate(AE))
        routed = exists(q.where(LUR.routed.is_(True)).correlate(AE))
        return routed if bool(values[0]["b"]) else not_(routed)

    col, kind = _RUN_COLUMNS[field]
    if op == "has":
        return col.isnot(None)
    if kind == "num":
        return _numeric_clause(col, op, values)
    if kind == "date":
        return _date_clause(col, op, values, ctx)
    if kind == "bool":
        return col == bool(values[0]["b"])
    return _text_clause(col, kind, op, values)


# ---------------------------------------------------------------------------
# Tool-call terms
# ---------------------------------------------------------------------------

def _table_name_clause(op: str, values: List[dict]):
    """``table:customer`` matches the stored name exactly or as its last
    dotted segment (``public.customer``); ``table:public.*`` uses wildcards."""
    if op == "wild":
        s = values[0]["s"]
        return or_(_wild(TUE.table_fqn, s), _wild(TUE.table_fqn, "*." + s))
    parts = []
    for v in values:
        s = v["s"].lower()
        parts.append(or_(func.lower(TUE.table_fqn) == s, TUE.table_fqn.ilike("%." + _escape_like(s), escape="\\")))
    return parts[0] if len(parts) == 1 else or_(*parts)


def not_a_decision():
    """Calls that are not decision steps (``kind`` is null on older rows)."""
    return or_(TE.kind.is_(None), TE.kind != "decision")


def _tool_condition(node: dict, ctx: CompileContext):
    if node["field"] == "tool.output" and not ctx.decision_detail:
        return and_(not_a_decision(), _tool_term(node, ctx))
    return _tool_term(node, ctx)


def _tool_term(node: dict, ctx: CompileContext):
    field, op, values = node["field"], node["op"], node["values"]
    col, kind = _TOOL_COLUMNS[field]
    if ctx.chat_source and field in ("tool.args", "tool.output") and op != "has":
        # A hit inside a memory call would tell what its private text says.
        text = and_(TE.tool_name.notin_(_MEMORY_TOOLS), _text_clause(col, kind, op, values))
        found = (ctx.output_matches or {}).get(node.get("_pos")) if field == "tool.output" else None
        return or_(text, TE.id.in_(found)) if found else text
    if kind == "table":
        q = select(TUE.id).where(TUE.step_id == TE.created_step_id)
        if op != "has":
            q = q.where(_table_name_clause(op, values))
        return exists(q.correlate(TE))
    if op == "has":
        return col.isnot(None)
    if kind == "enum":
        return col.in_(_status_values(values))
    if kind == "num":
        return _numeric_clause(col, op, values)
    return _text_clause(col, kind, op, values)


def _tool_exists(conditions: List[Any]):
    q = select(TE.id).where(TE.agent_execution_id == AE.id)
    for c in conditions:
        q = q.where(c)
    return exists(q.correlate(AE))


def _is_tool_term(node: dict) -> bool:
    return node["t"] == "term" and F.resolve(node["field"]).entity == F.TOOL


def is_call_group(node: dict) -> bool:
    """An AND/OR group whose every leaf is a tool term (no run term, no text)."""
    if node["t"] == "term":
        return _is_tool_term(node)
    if node["t"] in ("and", "or"):
        return all(is_call_group(c) for c in node["c"])
    return False


def _call_group(node: dict, ctx: CompileContext):
    """A call group as one condition on the call row (``tool_executions``)."""
    if node["t"] == "term":
        return _tool_condition(node, ctx)
    parts = [_call_group(c, ctx) for c in node["c"]]
    return and_(*parts) if node["t"] == "and" else or_(*parts)


# ---------------------------------------------------------------------------
# Bare text
# ---------------------------------------------------------------------------

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def is_id(s: str) -> bool:
    """A bare word that is an id (uuid): searched as an id, not as prose."""
    return bool(_UUID.fullmatch(s or ""))


def _id_run_clause(s: str):
    """The run an id names: the run, its conversation, its completion or the
    user message it answered."""
    return or_(AE.id == s, AE.report_id == s, AE.completion_id == s,
               AE.completion_id.in_(select(Completion.id).where(Completion.parent_id == s)))


def _id_call_clause(s: str, content_visible):
    """A call an id names: the call, the step it created, or an id the call
    was given or reported (a file id in its result summary, an object id in
    its arguments). Naming a call is metadata; what it was given or reported
    is content, read only where ``content_visible`` holds."""
    return or_(TE.id == s, TE.created_step_id == s,
               and_(content_visible,
                    or_(_contains(cast(TE.arguments_json, String), s), _contains(TE.result_summary, s))))


def _text_search(s: str, ctx: CompileContext):
    # The run's error, its prompt and its tool calls' text are all content.
    if ctx.chat_source and is_id(s):
        # An id is looked up where ids live. Searched as prose it matched
        # nothing, and zero rows read as "this id does not exist".
        s = s.lower()
        return or_(_id_run_clause(s), _tool_exists([_id_call_clause(s, _content_visible(ctx))]),
                   and_(_content_visible(ctx), _contains(AE.error_text, s)),
                   and_(_content_visible(ctx), _contains(AE.prompt_text, s)))
    return or_(
        and_(_content_visible(ctx), _contains(AE.error_text, s)),
        and_(
            _content_visible(ctx),
            or_(_contains(AE.prompt_text, s), _tool_exists([_contains(TE.error_message, s)])),
        ),
    )


# ---------------------------------------------------------------------------
# Tree walk
# ---------------------------------------------------------------------------

def _compile_node(node: dict, ctx: CompileContext):
    t = node["t"]
    if t == "text":
        return _text_search(node["s"], ctx)
    if t == "term":
        if _is_tool_term(node):
            clause = _tool_exists([_tool_condition(node, ctx)])
        else:
            clause = _run_term(node, ctx)
        return and_(clause, _content_visible(ctx)) if _reads_content(node) else clause
    if t == "not":
        return not_(_compile_node(node["c"], ctx))
    if t == "or":
        return or_(*[_compile_node(c, ctx) for c in node["c"]])
    if t == "and":
        tool_terms = [c for c in node["c"] if _is_tool_term(c)]
        others = [c for c in node["c"] if not _is_tool_term(c)]
        parts = [_compile_node(c, ctx) for c in others]
        if tool_terms:
            parts.append(_tool_exists([_tool_condition(c, ctx) for c in tool_terms]))
            if any(_reads_content(c) for c in tool_terms):
                parts.append(_content_visible(ctx))
        return and_(*parts)
    raise QueryError(0, f"Unknown node {t}")  # pragma: no cover


def compile_query(ast: dict, ctx: CompileContext) -> Optional[ColumnElement]:
    """The WHERE clause for a parsed query, or None for an empty query.

    The caller ANDs this with organization, scope, time range and the eval
    default; the compiler only ever expresses what the query says."""
    root = ast.get("root")
    if not root:
        return None
    return _compile_node(root, ctx)


def check_match_conditions(ast: dict) -> List[Any]:
    """Conditions on ``run_judge_checks`` for the judge.issue and judge.cause
    terms the query names at its top level: judge.issue:not_grounded lists
    those checks, not every check of the runs that have one."""
    root = ast.get("root")
    if not root:
        return []
    columns = {"judge.issue": RunJudgeCheck.issue, "judge.cause": RunJudgeCheck.cause}
    conds = []
    for n in root["c"] if root["t"] == "and" else [root]:
        if n["t"] == "term" and n["field"] in columns:
            col = columns[n["field"]]
            conds.append(and_(live_problem(), col.isnot(None) if n["op"] == "has"
                              else col.in_([v["s"] for v in n["values"]])))
    return conds


def tool_match_conditions(ast: dict, ctx: CompileContext) -> List[Any]:
    """Conditions on ``tool_executions`` for the tool terms the query mentions
    positively at the top level — used to mark the matching calls in a run
    row (``matched_tool_call_ids``). Terms under NOT/OR are not "matches"."""
    root = ast.get("root")
    if not root:
        return []
    nodes = root["c"] if root["t"] == "and" else [root]
    terms = [n for n in nodes if _is_tool_term(n)]
    conds = [_tool_condition(n, ctx) for n in terms]
    groups = [n for n in nodes if n["t"] in ("or", "and") and is_call_group(n)] if ctx.chat_source else []
    # A group made only of tool terms names one call too:
    # tool:execute_mcp (tool.output:a OR tool.output:b) returns the calls
    # whose result says a or b, not every call of a run where one did.
    conds += [_call_group(n, ctx) for n in groups]
    if any(_reads_content(n) for n in terms) or any(_group_reads_content(n) for n in groups):
        conds.append(_tool_rows_visible(ctx))
    for n in nodes:
        if ctx.chat_source and n["t"] == "text" and is_id(n["s"]):
            # A bare id on tool_calls returns the call it names; an id of the
            # run (run, conversation, completion) returns all of its calls.
            # The BOW source joins the run, so its columns can be read here.
            s = n["s"].lower()
            conds.append(or_(_id_call_clause(s, _content_visible(ctx)), _id_run_clause(s),
                             and_(_content_visible(ctx), _contains(AE.error_text, s)),
                             and_(_content_visible(ctx), _contains(AE.prompt_text, s))))
    return conds
