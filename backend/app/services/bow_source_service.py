"""Tabular BOW source. Every SQL statement starts with the caller's console scope."""
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import and_, case, func, null, select, cast, String, Integer

from app.ai.custom_decisions import DECISION_CUSTOM
from app.core.console_access import training_history_scope as resolve_console_scope
from app.core.decision_visibility import may_see_decision_detail, public_result
from app.models.agent_execution import AgentExecution as AE
from app.models.tool_execution import ToolExecution as TE
from app.models.step import Step
from app.models.user import User
from app.models.report import Report
from app.models.data_source import DataSource
from app.models.completion import Completion
from app.models.harness import Harness
from app.models.judge import RunJudgeCheck
from app.services.folder_monitoring import execution_links, readable_reports
from app.schemas.bow_source_schema import BowQuery, MAX_ROWS, MAX_GROUPS
from app.services.diagnosis.compiler import (
    check_match_conditions, compile_query, live_problem, not_a_decision, stale_clause, tool_match_conditions,
)
from app.services.private_content import visible_clause
from app.services.diagnosis.grammar import top_level_terms
from app.services.memory_privacy import MEMORY_TOOL_NAMES
from app.services.usage_sharing import is_shareable


def _not_memory(expr):
    """A call's text, except a memory tool's: memory is private to its owner
    (memory_privacy), so its entry text never leaves as a column, a group or
    a metric. The Trace shows those calls by name and status only."""
    return case((TE.tool_name.in_(MEMORY_TOOL_NAMES), None), else_=expr)
from app.services.diagnosis.service import diagnosis_service, RunQueryParams, _utc_naive


def _judge_flag(check, when_problem, not_applicable=None):
    """One judge check as a yes/no column: NULL when the run was not judged or
    the check did not apply to it. A problem the second look rejected is none."""
    problem = case((live_problem(), when_problem), else_=not when_problem)
    if not_applicable:
        problem = case((RunJudgeCheck.answer == not_applicable, null()), else_=problem)
    return (select(problem).where(RunJudgeCheck.agent_execution_id == AE.id, RunJudgeCheck.check_key == check)
            .correlate(AE).scalar_subquery())


_HARNESS = select(Harness.name).where(Harness.id == AE.harness_id).correlate(AE).scalar_subquery()

RUN_FIELDS = {
    "run_id": AE.id, "report_id": AE.report_id, "completion_id": AE.completion_id,
    # A run has two completions: its reply (completion_id) and the user
    # message it answered. The Trace shows both, and completion_id: finds the
    # run by either, so the row carries both for the reader to match.
    "user_message_id": select(Completion.parent_id).where(Completion.id == AE.completion_id)
                       .correlate(AE).scalar_subquery(),
    "created_at": AE.created_at, "prompt": AE.prompt_text, "error": AE.error_text,
    "user_id": AE.user_id, "user_name": User.name, "user_email": User.email,
    "report_title": Report.title, "platform": AE.platform,
    "model": AE.primary_model_id, "provider": AE.primary_provider,
    "cost_usd": AE.total_cost_usd, "cost_is_partial": AE.cost_is_partial,
    "tokens": AE.total_tokens, "input_tokens": AE.prompt_tokens, "output_tokens": AE.completion_tokens,
    "cache_read_tokens": AE.cache_read_tokens, "duration_ms": AE.total_duration_ms,
    "feedback_direction": AE.feedback_direction, "feedback_message": AE.feedback_message,
    "judge_confidence": AE.judge_response_score,
    "judge_status": AE.judge_status, "judge_version": AE.judge_version, "user_reaction": AE.user_reaction,
    "judge_grounded": _judge_flag("grounded", False, "no_claims"),
    "judge_followed_instructions": _judge_flag("followed_instructions", False, "none_apply"),
    "judge_right_data": _judge_flag("right_data", False, "no_data"),
    "judge_asked_well": _judge_flag("asked_well", False, "did_not_ask"),
    "judge_missing_context": _judge_flag("missing_context", True),
    "harness": _HARNESS,
    # Scores of the earlier judge; empty for runs judged since (judge_version 2).
    "judge_instructions": AE.judge_instructions_score, "judge_context": AE.judge_context_score,
    "tool_count": AE.tool_count, "failed_tool_count": AE.failed_tool_count,
    "turn": AE.turn_index, "eval": AE.is_eval_run,
    # Outcome (app/services/step_outcome.py, diagnosis/rollup.run_outcome).
    "outcome": AE.outcome, "outcome_source": AE.outcome_source,
    "error_step_count": AE.step_error_count, "empty_step_count": AE.step_empty_count,
    # The run that delegated this one (a sub-agent's run names its parent).
    "parent_run_id": AE.parent_agent_execution_id,
}
TOOL_FIELDS = {
    "call_id": TE.id, "run_id": TE.agent_execution_id, "report_id": AE.report_id,
    "created_at": TE.created_at, "tool": TE.tool_name, "action": TE.tool_action,
    "attempt": TE.attempt_number, "duration_ms": TE.duration_ms,
    "error": TE.error_message, "output_preview": _not_memory(TE.result_summary),
    "outcome": TE.outcome, "action_index": TE.action_index, "started_at": TE.started_at,
    "step_id": TE.created_step_id, "args_preview": _not_memory(cast(TE.arguments_json, String)),
    # The code of the step the call created (create_data, ...). It is the
    # step's current code: a later rerun or edit of that step replaces it.
    "code": Step.code,
}
# One row per question the judge answered about a run.
CHECK_FIELDS = {
    "run_id": AE.id, "report_id": AE.report_id, "created_at": AE.created_at,
    "user_name": User.name, "model": AE.primary_model_id, "harness": _HARNESS, "judge_status": AE.judge_status,
    "check": case((RunJudgeCheck.source == "builtin", RunJudgeCheck.check_key), else_="custom"),
    "check_source": RunJudgeCheck.source, "result": RunJudgeCheck.answer, "probability": RunJudgeCheck.probability,
    "problem": live_problem(), "issue": RunJudgeCheck.issue, "verdict": RunJudgeCheck.verdict,
    "found_by": RunJudgeCheck.found_by, "cause": RunJudgeCheck.cause, "call_id": RunJudgeCheck.tool_execution_id,
}
DATASET_FIELDS = {"runs": RUN_FIELDS, "tool_calls": TOOL_FIELDS, "judge_checks": CHECK_FIELDS}
# Row columns only: code is long, and is withheld per step (see _redact_code).
ROW_ONLY = {"code"}
# Row columns read after the query, one value per row; never grouped or
# aggregated. runs: the answer the user saw (what the run's Trace shows, to
# the same readers: rows reach only readers who may open those runs), the
# judge's reasoning, the instructions loaded. tool_calls: the agents the call
# worked on, failed calls included.
DERIVED = {
    "runs": {"answer", "judge_reasoning", "judge_issues", "instructions_loaded"},
    "tool_calls": {"step_agent_ids", "step_agent_names", "step_connection_names", "step_number", "output"},
    "judge_checks": {"question", "why", "quote", "suggested_fix"},
}
# Columns that carry run content. For a run that used a private connection and
# belongs to someone else they read as NULL, in rows, filters, groups and
# aggregates alike (app/services/private_content.py); the row itself stays.
CONTENT_COLUMNS = {
    "runs": {"prompt", "report_title", "error", "feedback_message"},
    "tool_calls": {"error", "output_preview", "args_preview", "code", "step_id"},
    # A private run's trace names its problems and nothing else.
    "judge_checks": {"result", "probability", "cause", "call_id"},
}
CONTENT_DERIVED = {"answer", "judge_reasoning", "why", "quote", "suggested_fix"}
MAX_ANSWER_CHARS = 4000
# output: a call's full result, as its Trace shows it. Read per named call
# (call_id:/run_id:/step_id: in the query), never in bulk.
MAX_OUTPUT_CHARS = 20_000
MAX_OUTPUT_ROWS = 50
OUTPUT_NAMING_FIELDS = ("call_id", "run_id", "step_id")
MAX_CODE_CHARS = 20_000
NUMERIC = {"cost_usd", "tokens", "input_tokens", "output_tokens", "cache_read_tokens", "duration_ms", "tool_count", "failed_tool_count", "turn",
           "error_step_count", "empty_step_count", "action_index", "step_number",
           "judge_confidence", "judge_instructions", "judge_context", "attempt", "feedback_direction",
           "judge_version", "probability"}
DEFAULT_COLUMNS = {
    "runs": ["run_id", "report_id", "created_at", "agent_names", "user_name", "prompt", "status",
             "cost_usd", "cost_is_partial", "tokens", "duration_ms", "failed_tool_count"],
    "tool_calls": ["call_id", "run_id", "report_id", "created_at", "tool", "action", "status",
                   "attempt", "duration_ms", "error", "output_preview"],
    "judge_checks": ["run_id", "report_id", "created_at", "check", "result", "problem", "issue", "verdict", "cause",
                     "why", "suggested_fix"],
}


def catalog():
    """Static schemas contain no user data or hidden agent names."""
    return {"bow." + dataset: list(fields) + ["status", "agent_id", "agent_name", "day", "hour", "week"]
            + (["agent_ids", "agent_names"] if dataset == "runs" else []) + sorted(DERIVED[dataset])
            for dataset, fields in DATASET_FIELDS.items()}


def column_type(name):
    if name in NUMERIC:
        return "number"
    if name in {"agent_ids", "agent_names", "step_agent_ids", "step_agent_names", "step_connection_names",
                "instructions_loaded", "judge_issues"}:
        return "array"
    if name in {"eval", "cost_is_partial", "problem", "judge_grounded", "judge_followed_instructions", "judge_right_data",
                "judge_asked_well", "judge_missing_context"}:
        return "boolean"
    return "datetime" if name == "created_at" else "string"


async def _redact_code(db, user, records):
    """Blank code where the step's rows are withheld from this reader.

    Same boundary as the query/step read paths (query_service, read_query):
    SQL reveals the schema, tables and filters behind rows the reader may not
    see, so a withheld snapshot hides its code too. Decided once per step."""
    from app.services.viewer_data_policy import resolve_step_data
    withheld = {}
    for row in records:
        step_id, report_id = row.pop("_code_step_id", None), row.pop("_code_report_id", None)
        if not row.get("code"):
            row["code"] = None
            continue
        key = (step_id, report_id)
        if key not in withheld:
            step = await db.get(Step, step_id)
            report = await db.get(Report, report_id) if report_id else None
            withheld[key] = report is None or (await resolve_step_data(db, step, report, user)).withheld
        row["code"] = None if withheld[key] else row["code"][:MAX_CODE_CHARS]


def _query_notices(q, ast):
    """Notes printed beside the result, for the traps a query can fall in
    without an error. The query itself runs unchanged."""
    from app.services.diagnosis.grammar import mentions_field
    notes = []
    if q.dataset == "tool_calls" and ast and mentions_field(ast, "status"):
        notes.append('Note: "status:" filters by the RUN\'s status, also on tool_calls: it returns every call '
                     'of the matching runs. To filter calls by their own result use "tool.status:" (did the call '
                     'fail) or "tool.outcome:" (ok / empty / error, error bodies included).')
    return notes


def _empty_notices(ast, start, end):
    """Why a query matched nothing, from what the service actually did. A
    reader told only "0 rows" concludes the thing does not exist; these are
    the other reasons, so the answer names the right one."""
    from app.services.diagnosis.compiler import is_id
    words = [t["s"] for t in top_level_terms(ast) if t["t"] == "text"] if ast else []
    prose = [w for w in words if not is_id(w)]
    notes = [f"Note: 0 rows. Searched {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC only; runs outside "
             "that window, in conversations this user cannot open, or in the current conversation (unless "
             "named with report_id:/run_id:) are not searched. Say which of these may apply; do not say the "
             "item does not exist."]
    if prose:
        notes.append('Bare words (' + ", ".join(repr(w) for w in prose[:3]) + ') search only the prompt, '
                     'the run error and tool error messages. For a value inside a call use tool.args: or '
                     'tool.output:; for a user, agent or tool use user:, agent:, tool:.')
    if len(words) > 1 and ast and ast.get("root", {}).get("t") == "and":
        notes.append("Words or ids separated by spaces must ALL match the same row (AND). To match any of them, "
                     "join them with OR: (id1 OR id2).")
    return notes


# tool.output in the chat also searches calls' full results. They can be
# encrypted at rest, so the service reads and searches them, bounded.
MAX_RESULT_SCAN = 20_000


def _output_terms(ast, dataset="tool_calls"):
    """(term, sibling tool terms) for each tool.output term that searches text.
    Siblings are the other tool terms of the top-level AND group: they narrow
    which results are read. A term directly in that group shares its call with
    them. On tool_calls, a group made only of tool terms is a condition on the
    call row too (compiler.tool_match_conditions), so a term inside it
    (tool:x (tool.output:a OR tool.output:b)) shares the call as well;
    anywhere else it may be another call of the run, so it reads unnarrowed."""
    from app.services.diagnosis import fields as F
    from app.services.diagnosis.compiler import is_call_group
    root = (ast or {}).get("root")
    if not root:
        return []
    top = root["c"] if root["t"] == "and" else [root]

    def is_tool_term(n):
        return n["t"] == "term" and F.resolve(n["field"]).entity == F.TOOL

    out = []
    for branch in top:
        stack = [branch]
        while stack:
            node = stack.pop()
            children = node.get("c")
            stack.extend(children if isinstance(children, list) else [children] if isinstance(children, dict) else [])
            if node["t"] == "term" and node["field"] == "tool.output" and node["op"] != "has":
                narrow = node is branch or (dataset == "tool_calls" and is_call_group(branch))
                siblings = [c for c in top if narrow and c is not branch and is_tool_term(c) and c["field"] != "tool.output"]
                out.append((node, siblings))
    return out


def _text_matcher(op, values):
    import re
    if op == "wild":
        pattern = ".*".join(re.escape(part) for part in values[0]["s"].lower().split("*"))
        rx = re.compile(pattern, re.S)
        return lambda text: bool(rx.search(text))
    needles = [v["s"].lower() for v in values]
    return lambda text: any(n in text for n in needles)


def _searchable_text(result):
    """The text tool.output matches in a full result: what the tool said.
    The top level is BOW's envelope (success, error_message, file_id ...):
    its values count (a connection or file name), its key names do not, or
    "error" would match every call through the always-present error_message
    key. Below it is the tool's own response, keys included ({"error": ...})."""
    import json
    parts = []

    def walk(value, keys):
        if isinstance(value, dict):
            for k, v in value.items():
                if keys:
                    parts.append(str(k))
                walk(v, True)
        elif isinstance(value, list):
            for v in value:
                walk(v, True)
        elif value is not None and not isinstance(value, bool):
            parts.append(value if isinstance(value, str) else json.dumps(value, default=str))
    walk(result, False)
    return "\n".join(parts).lower()


# The full-result search shares the BOW query's deadline (bow_client, 30s):
# past this budget it stops with a message that says how to narrow, instead of
# being cancelled with nothing to show.
RESULT_SCAN_SECONDS = 15.0
RESULT_SCAN_BATCH = 500


async def _search_full_results(db, base, ast, ctx, dataset="tool_calls"):
    """Find each tool.output term's text inside calls' full results, and hand
    the matching call ids to the compiler (ctx.output_matches).

    Read here, not in SQL: result_json may be encrypted at rest, and then
    only the application can read it. Results of calls that created a step
    are left out (their rows follow the step's own visibility; their errors
    are in tool.error), and so are memory calls (private to their owner).
    Terms that read the same calls share one pass over them, in batches,
    within RESULT_SCAN_SECONDS."""
    import json
    import time
    from app.services.diagnosis.compiler import _tool_condition
    terms = _output_terms(ast, dataset)
    if not terms:
        return
    ctx.output_matches = {}
    groups = {}
    for node, siblings in terms:
        key = json.dumps(siblings, sort_keys=True, default=str)
        groups.setdefault(key, (siblings, []))[1].append(node)
    started = time.monotonic()
    for siblings, nodes in groups.values():
        stmt = (diagnosis_service._from(select(TE.id)).join(TE, TE.agent_execution_id == AE.id)
                .where(*base, TE.result_json.isnot(None), TE.created_step_id.is_(None),
                       TE.tool_name.notin_(MEMORY_TOOL_NAMES),
                       *([] if ctx.decision_detail else [not_a_decision()]), *[_tool_condition(c, ctx) for c in siblings],
                       # Results of a run private to someone else are not read at all.
                       visible_clause(ctx.viewer_id))
                .limit(MAX_RESULT_SCAN + 1))
        ids = [str(i) for i in (await db.execute(stmt)).scalars().all()]
        if len(ids) > MAX_RESULT_SCAN:
            raise ValueError(f"tool.output reads each call's full result, and this query would read more than "
                             f"{MAX_RESULT_SCAN:,} calls. Add tool:<name> (e.g. tool:execute_mcp) or narrow the "
                             "time window.")
        matchers = [(n.get("_pos"), _text_matcher(n["op"], n["values"])) for n in nodes]
        found = {pos: [] for pos, _ in matchers}
        for i in range(0, len(ids), RESULT_SCAN_BATCH):
            if time.monotonic() - started > RESULT_SCAN_SECONDS:
                raise ValueError(f"tool.output read {i:,} of {len(ids):,} calls' full results in "
                                 f"{RESULT_SCAN_SECONDS:.0f}s and stopped. Narrow the time window (e.g. one day), "
                                 "or add tool:<name>, then run it again. output_preview (the call's summary) is "
                                 "searched in SQL and is fast for short messages.")
            for cid, result in (await db.execute(
                    select(TE.id, TE.result_json).where(TE.id.in_(ids[i:i + RESULT_SCAN_BATCH])))).all():
                if result is None:
                    continue
                text = _searchable_text(result)
                for pos, matches in matchers:
                    if matches(text):
                        found[pos].append(str(cid))
        ctx.output_matches.update(found)


async def _agentless_notices(db, base, ast):
    """agent: and folder: read the agents a call records. Calls made before
    calls recorded their agent (they also have no outcome) cannot match
    through it: say how many the window holds, so a low count is not read as
    a true one."""
    from app.services.diagnosis.grammar import mentions_field
    if not ast or not (mentions_field(ast, "agent") or mentions_field(ast, "folder")):
        return []
    from app.services.step_outcome import _DONE_STATUSES
    n = await db.scalar(diagnosis_service._from(select(func.count(TE.id))).join(TE, TE.agent_execution_id == AE.id)
                        .where(*base, TE.agent_ids.is_(None), TE.outcome.is_(None),
                               TE.status.in_(sorted(_DONE_STATUSES))))
    if not n:
        return []
    return [f"Note: {n:,} calls in this window were made before each call recorded its agent; agent: and folder: "
            "can match their runs only when the run's agents were recorded, which misses runs whose calls failed. "
            "To count them by agent, query without agent:/folder: and group by step_agent_names (worked out per "
            "call)."]


async def _unknown_agent_notices(db, organization, scope_ids, ast):
    """agent: values that name no agent this reader can see (a folder's name,
    a typo), with the names that do exist, so an empty result is not read as
    "nothing happened"."""
    from sqlalchemy import or_
    from app.services.diagnosis.compiler import _ci_eq, _wild
    terms, stack = [], [(ast or {}).get("root")]
    while stack:
        node = stack.pop()
        if not node:
            continue
        if node["t"] == "term" and node["field"] == "agent" and node["op"] != "has":
            terms.append(node)
        children = node.get("c")
        stack.extend(children if isinstance(children, list) else [children] if isinstance(children, dict) else [])
    if not terms:
        return []
    visible = select(DataSource.name).where(DataSource.organization_id == str(organization.id))
    if scope_ids is not None:
        visible = visible.where(DataSource.id.in_(scope_ids))
    notes = []
    for t in terms:
        values = [v["s"] for v in t["values"]]
        match = _wild(DataSource.name, values[0]) if t["op"] == "wild" else or_(*[_ci_eq(DataSource.name, v) for v in values])
        if await db.scalar(visible.where(match).limit(1)) is None:
            names = sorted({n for n in (await db.execute(visible.limit(50))).scalars() if n})
            notes.append(f'agent:{", ".join(values)} matches no agent (a folder is not an agent). '
                         f'Agents: {", ".join(names) or "none in scope"}.')
    return notes


def _instruction_label(item):
    """An instruction as instructions_loaded lists it: its title, else the
    first line of its text, short."""
    if not isinstance(item, dict):
        return None
    label = (item.get("title") or "").strip()
    if not label:
        text = (item.get("text") or "").strip()
        label = text.splitlines()[0].strip() if text else ""
        if len(label) > 80:
            label = label[:79].rstrip() + "…"
    return label[:200] or None


async def _step_numbers(db, call_ids):
    """Each call's position in its run, 1 = first, counting every call of the
    run (also those the query did not return), in the order the run made them.
    action_index restarts with each planner decision, so it cannot order a run."""
    runs = select(TE.agent_execution_id).where(TE.id.in_(call_ids)).distinct()
    out, last, n = {}, None, 0
    for cid, run in (await db.execute(
        select(TE.id, TE.agent_execution_id).where(TE.agent_execution_id.in_(runs))
        .order_by(TE.agent_execution_id, func.coalesce(TE.started_at, TE.created_at), TE.action_index, TE.created_at, TE.id)
    )).all():
        n = n + 1 if run == last else 1
        last = run
        out[str(cid)] = n
    return out


async def _step_connections(db, call_ids):
    """The connections each call read, by name: an MCP call's own connection,
    and for a data call the connection of each table it named, looked up in
    the agent the table was named under. A table no connection of that agent
    holds is left out rather than guessed."""
    from app.models.connection import Connection
    from app.models.connection_table import ConnectionTable
    from app.models.domain_connection import domain_connection

    calls = (await db.execute(select(TE.id, TE.arguments_json).where(TE.id.in_(call_ids)))).all()
    direct, by_table = {}, {}
    for cid, args in calls:
        args = args if isinstance(args, dict) else {}
        if args.get("connection_id"):
            direct[str(cid)] = str(args["connection_id"])
        for entry in args.get("tables_by_source") or []:
            if isinstance(entry, dict) and entry.get("data_source_id") and not str(entry["data_source_id"]).startswith("builtin:"):
                for t in entry.get("tables") or []:
                    by_table.setdefault(str(cid), []).append((str(entry["data_source_id"]), str(t)))
    agents = {a for pairs in by_table.values() for a, _ in pairs}
    table_conn = {}
    if agents:
        for agent, conn, name in (await db.execute(
            select(domain_connection.c.data_source_id, ConnectionTable.connection_id, ConnectionTable.name)
            .join(ConnectionTable, ConnectionTable.connection_id == domain_connection.c.connection_id)
            .where(domain_connection.c.data_source_id.in_(agents))
        )).all():
            for key in {name.lower(), name.lower().rsplit(".", 1)[-1]}:
                table_conn.setdefault((str(agent), key), set()).add(str(conn))
    wanted = set(direct.values()) | {c for v in table_conn.values() for c in v}
    conn_names = {str(i): n for i, n in (await db.execute(
        select(Connection.id, Connection.name).where(Connection.id.in_(wanted))))} if wanted else {}
    out = {}
    for cid, _ in calls:
        cid = str(cid)
        found = [direct[cid]] if cid in direct else []
        for agent, table in by_table.get(cid, []):
            low = table.lower()
            conns = table_conn.get((agent, low)) or table_conn.get((agent, low.rsplit(".", 1)[-1])) or set()
            if len(conns) == 1:
                found += list(conns)
        names_ = []
        for c in found:
            n = conn_names.get(c)
            if n and n not in names_:
                names_.append(n)
        out[cid] = names_
    return out


MAX_INFERRED_AGENTS = 2_000


async def _infer_step_agents(db, call_ids):
    """The agents of calls that have none recorded, worked out now the way the
    server records them (step_outcome.step_agent_ids): calls from before agents
    were recorded per call, and older than the window the server filled on
    upgrade. Read, never written. A call it still cannot place (a connection
    several agents share, with none of them pinned to the conversation) stays
    empty."""
    from app.services.step_outcome import owner_queries, pick_owner, step_agent_ids
    out, owners_of, unplaced = {}, {}, 0
    within = call_ids[:MAX_INFERRED_AGENTS]
    for start in range(0, len(within), 500):
        batch = within[start:start + 500]
        for row in (await db.execute(
                select(TE.id, TE.tool_name, TE.arguments_json, TE.result_json, TE.agent_execution_id)
                .where(TE.id.in_(batch), TE.agent_ids.is_(None)))).all():
            ids = step_agent_ids(row)
            args = row.arguments_json if isinstance(row.arguments_json, dict) else {}
            conn_id = args.get("connection_id")
            if not ids and conn_id:
                key = (str(conn_id), str(row.agent_execution_id))
                if key not in owners_of:
                    owners, in_run = [(await db.execute(q)).scalars().all()
                                      for q in owner_queries(conn_id, row.agent_execution_id)]
                    owners_of[key] = pick_owner(owners, in_run)
                ids = owners_of[key]
            if ids:
                out[str(row.id)] = [str(i) for i in ids]
            elif conn_id:
                unplaced += 1
    return out, unplaced, len(call_ids) - len(within)


async def _fill_checks(db, derived, records, viewer_id, decision_detail):
    """The judge_checks texts, in place. They quote the conversation, so a run
    private to someone else has none. An organization's own question is shown
    only to the people who can read it where it is written."""
    from app.ai.agents.judge.checks import BUILTIN
    from app.services.private_content import hidden_run_ids
    checks = {str(c.id): c for c in (await db.execute(
        select(RunJudgeCheck).where(RunJudgeCheck.id.in_([r["_check_id"] for r in records])))).scalars().all()}
    withheld = await hidden_run_ids(db, {c.agent_execution_id for c in checks.values()}, viewer_id)
    for row in records:
        check = checks.get(str(row["_check_id"]))
        own = check is not None and check.source != "builtin"
        closed = check is None or str(check.agent_execution_id) in withheld or (own and not decision_detail)
        for name in derived & CONTENT_DERIVED:
            row[name] = None if closed else getattr(check, name)
        if "question" in derived and check is not None:
            builtin = BUILTIN.get(check.check_key)
            row["question"] = builtin.question if builtin else check.question if decision_detail else None


async def _fill_derived(db, dataset, derived, records, viewer_id=None):
    """Fill the DERIVED row columns in place. Reads only rows already admitted.
    Returns notes on what could not be filled."""
    notes = []
    if not records:
        return notes
    if dataset == "tool_calls":
        ids = [r["_call_id"] for r in records if r.get("_call_id")]
        recorded = {str(i): a for i, a in (await db.execute(
            select(TE.id, TE.agent_ids).where(TE.id.in_(ids)))).all()} if ids else {}
        agent_ids = {i: (a or []) for i, a in recorded.items()}
        if {"step_agent_ids", "step_agent_names"} & derived:
            # Once per call: a call can be listed on several rows (one per
            # agent its run is credited with, when agent_name is requested).
            missing = list(dict.fromkeys(i for i in ids if recorded.get(str(i)) is None))
            inferred, unplaced, skipped = await _infer_step_agents(db, missing)
            agent_ids.update(inferred)
            if skipped:
                notes.append(f"Note: {skipped:,} of these calls have no recorded step agent and it was not worked out "
                             f"(only the first {MAX_INFERRED_AGENTS:,} such calls are). Their step agent is unknown, "
                             "not none: narrow the time window or the query to have it worked out.")
            if unplaced:
                notes.append(f"Note: {unplaced} of these calls have no step agent: each went through a connection "
                             "several agents share, in a conversation that pinned none of them, so the call alone "
                             "cannot tell which agent made it. Count them as unattributed; do not drop them.")
        names = {}
        wanted = {a for v in agent_ids.values() for a in v}
        if wanted and "step_agent_names" in derived:
            names = {str(i): n for i, n in (await db.execute(
                select(DataSource.id, DataSource.name).where(DataSource.id.in_(wanted)))).all()}
        connections = await _step_connections(db, ids) if ids and "step_connection_names" in derived else {}
        positions = await _step_numbers(db, ids) if ids and "step_number" in derived else {}
        for row in records:
            ids_ = [str(a) for a in agent_ids.get(str(row.get("_call_id")), [])]
            if "step_agent_ids" in derived:
                row["step_agent_ids"] = ids_
            if "step_agent_names" in derived:
                row["step_agent_names"] = [names[a] for a in ids_ if a in names]
            if "step_connection_names" in derived:
                row["step_connection_names"] = connections.get(str(row.get("_call_id")), [])
            if "step_number" in derived:
                row["step_number"] = positions.get(str(row.get("_call_id")))
        return notes
    from app.models.completion import Completion
    from app.models.completion_block import CompletionBlock
    run_ids = [str(r.get("run_id") or r.get("_run_id")) for r in records if r.get("run_id") or r.get("_run_id")]
    if not run_ids:
        return notes
    answers, reasoning, loaded = {}, {}, {}
    if "answer" in derived:
        # The run's last block with text: what the Trace shows as the reply.
        for run_id, content in (await db.execute(
            select(CompletionBlock.agent_execution_id, CompletionBlock.content)
            .where(CompletionBlock.agent_execution_id.in_(run_ids), CompletionBlock.content.isnot(None))
            .order_by(CompletionBlock.agent_execution_id, CompletionBlock.block_index)
        )).all():
            text = (content or "").strip()
            if text:
                answers[str(run_id)] = text[:MAX_ANSWER_CHARS]
    if "judge_reasoning" in derived:
        head = Completion.__table__.alias("head")
        sys_c = Completion.__table__.alias("sys_c")
        for run_id, judge in (await db.execute(
            select(AE.id, head.c.judge_json)
            .join(sys_c, sys_c.c.id == AE.completion_id)
            .join(head, head.c.id == func.coalesce(sys_c.c.parent_id, sys_c.c.id))
            .where(AE.id.in_(run_ids))
        )).all():
            if isinstance(judge, dict):
                parts = [f"{k}: {v.get('reasoning')}" for k, v in judge.items()
                         if isinstance(v, dict) and v.get("reasoning")]
                reasoning[str(run_id)] = " | ".join(parts) or None
        # The current judge explains only the problems it looked at twice. An
        # organization's own question stays out: the text gives it away.
        explained = {}
        for check in (await db.execute(
            select(RunJudgeCheck).where(RunJudgeCheck.agent_execution_id.in_(run_ids), live_problem(), RunJudgeCheck.source == "builtin")
            .order_by(RunJudgeCheck.check_key))).scalars().all():
            if check.why:
                explained.setdefault(str(check.agent_execution_id), []).append(
                    f"{check.issue} ({check.verdict or 'flagged'}): {check.why}")
        reasoning.update({run_id: " | ".join(parts) for run_id, parts in explained.items()})
    issues = {}
    if "judge_issues" in derived:
        for run_id, issue in (await db.execute(
            select(RunJudgeCheck.agent_execution_id, RunJudgeCheck.issue)
            .where(RunJudgeCheck.agent_execution_id.in_(run_ids), live_problem())
            .distinct().order_by(RunJudgeCheck.issue))).all():
            issues.setdefault(str(run_id), []).append(issue)
    if "instructions_loaded" in derived:
        from app.models.context_snapshot import ContextSnapshot
        for snap in (await db.execute(
            select(ContextSnapshot).where(ContextSnapshot.agent_execution_id.in_(run_ids))
        )).scalars().all():
            view = snap.context_view_json if isinstance(snap.context_view_json, dict) else {}
            # Written as ``instructions_usage`` (agent_v2 snapshot dump); older
            # snapshots kept them under static.instructions.items.
            items = view.get("instructions_usage")
            if not isinstance(items, list):
                static = view.get("static") if isinstance(view.get("static"), dict) else {}
                ins = static.get("instructions")
                items = ins.get("items") if isinstance(ins, dict) else None
            bucket = loaded.setdefault(str(snap.agent_execution_id), [])
            for item in items or []:
                label = _instruction_label(item)
                if label and label not in bucket:
                    bucket.append(label)
    from app.services.private_content import hidden_run_ids
    withheld = await hidden_run_ids(db, run_ids, viewer_id) if derived & CONTENT_DERIVED else set()
    for row in records:
        rid = str(row.get("run_id") or row.get("_run_id"))
        if "answer" in derived:
            row["answer"] = None if rid in withheld else answers.get(rid)
        if "judge_reasoning" in derived:
            row["judge_reasoning"] = None if rid in withheld else reasoning.get(rid)
        if "judge_issues" in derived:
            row["judge_issues"] = issues.get(rid, [])
        if "instructions_loaded" in derived:
            row["instructions_loaded"] = loaded.get(rid, [])
    return notes


async def _fill_output(db, organization, user, records, decision_detail):
    """Fill ``output``: each call's full result, shaped as the Trace shows it
    (serializers.completion_v2): rows bounded to the preview, the display
    redactor applied, memory calls reduced to their status. Withheld where the
    call's step is withheld from this reader, as ``code`` is (_redact_code). A
    decision step is its public side unless ``decision_detail``."""
    import json
    from app.ai.llm.pii.loader import load_redactor_for_org
    from app.serializers.completion_v2 import project_tool_result_for_ui
    from app.services.viewer_data_policy import resolve_step_data
    from sqlalchemy.ext.asyncio import async_sessionmaker

    ids = [r["_call_id"] for r in records if r.get("_call_id")]
    # Calls of a run that used a private connection and belongs to someone
    # else carry no output (app/services/private_content.py): never loaded.
    results = {str(i): (name, kind, res) for i, name, kind, res in (await db.execute(
        select(TE.id, TE.tool_name, TE.kind, TE.result_json)
        .join(AE, AE.id == TE.agent_execution_id)
        .where(TE.id.in_(ids), visible_clause(str(user.id))))).all()} if ids else {}
    try:
        redactor = await load_redactor_for_org(str(organization.id), async_sessionmaker(db.bind, expire_on_commit=False))
    except Exception:
        redactor = None
    withheld = {}
    for row in records:
        step_id, report_id = row.pop("_out_step_id", None), row.pop("_out_report_id", None)
        name, kind, result = results.get(str(row.get("_call_id")), (None, None, None))
        if result is None:
            row["output"] = None
            continue
        if step_id:
            key = (step_id, report_id)
            if key not in withheld:
                step = await db.get(Step, step_id)
                report = await db.get(Report, report_id) if report_id else None
                withheld[key] = (step is None or report is None
                                 or (await resolve_step_data(db, step, report, user)).withheld)
            if withheld[key]:
                row["output"] = None
                continue
        if name in MEMORY_TOOL_NAMES:
            result = {"success": result.get("success")} if isinstance(result, dict) and "success" in result else {}
        if kind == "decision" and not decision_detail:
            result = public_result(result)
        shaped = project_tool_result_for_ui(result)
        if redactor is not None:
            shaped = redactor.redact_deep(shaped)
        text = json.dumps(shaped, ensure_ascii=False, default=str)
        row["output"] = text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + " …[truncated]"


def _current_report_opt_in(ast, report_id):
    """What the query admits of the conversation that is running it, which
    is otherwise excluded (self-observation; see bow-training-source.md).

    Only an explicit top-level name counts: ``report_id:<it>`` admits the
    whole conversation (None = no exclusion), ``run_id:<x>`` admits those runs
    (a list of clauses to OR into the exclusion). Broad queries, and names
    under OR or NOT, admit nothing. The query is stored in the recipe, so a
    refresh admits exactly what the first execution did."""
    named_runs = []
    for term in top_level_terms(ast):
        if term["t"] != "term" or term["field"] not in ("report_id", "run_id") or term["op"] not in ("eq", "any"):
            continue
        values = [v["s"] for v in term["values"]]
        if term["field"] == "report_id" and report_id in values:
            return None
        if term["field"] == "run_id":
            named_runs += values
    return [AE.id.in_(named_runs)] if named_runs else []


async def _contributing_agents(db, base, scope_ids):
    """The agents a result's rows came from: every agent a matching run was
    given or used, and its conversation's pinned agents - the attribution the
    scoped-manager rule reads (folder_monitoring.out_of_scope_runs). This is
    the scope a reader needs to read the result, instead of the querier's
    whole console scope (which locked out managers of exactly these agents).
    None (org-wide) when some matching run is attributable to no agent;
    never wider than the querier's own scope."""
    from sqlalchemy import exists, union
    from app.models.agent_execution import execution_exposed_agents as exposed, folder_execution_agents as used
    from app.models.report_data_source_association import report_data_source_association as pins

    matched = diagnosis_service._from(select(AE.id)).where(*base).correlate(None)
    matched_reports = diagnosis_service._from(select(AE.report_id)).where(*base, AE.report_id.isnot(None)).correlate(None)
    unattributed = await db.scalar(diagnosis_service._from(select(AE.id)).where(
        *base,
        ~exists().where(exposed.c.execution_id == AE.id),
        ~exists().where(used.c.execution_id == AE.id),
        ~exists().where(pins.c.report_id == AE.report_id),
    ).limit(1))
    if unattributed is not None:
        return scope_ids
    agents = sorted(str(a) for a in await db.scalars(union(
        select(exposed.c.agent_id).where(exposed.c.execution_id.in_(matched)),
        select(used.c.agent_id).where(used.c.execution_id.in_(matched)),
        select(pins.c.data_source_id).where(pins.c.report_id.in_(matched_reports)),
    )))
    if scope_ids is not None and not set(agents) <= set(scope_ids):
        return list(scope_ids)
    return agents


class BowSourceService:
    async def query(self, db, organization, user, request, *, exclude_report_id=None):
        q = request if isinstance(request, BowQuery) else BowQuery.model_validate(request)
        scope = await resolve_console_scope(db, organization, user)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        r = q.time_range
        if r.relative:
            n = int(r.relative[:-1])
            delta = timedelta(days=n) if r.relative[-1] == "d" else timedelta(hours=n)
            start, end = now - delta, now
        else:
            if r.start.tzinfo is None or r.end.tzinfo is None:
                raise ValueError("Explicit start/end must include a timezone")
            start, end = _utc_naive(r.start), _utc_naive(r.end)
        if not timedelta(0) < end - start <= timedelta(days=366):
            raise ValueError("Time range must be positive and at most 366 days")
        if q.dataset == "artifacts":
            from app.services.bow_artifacts import query_artifacts
            return await query_artifacts(db, organization, user, q, start, end)
        p = RunQueryParams(q=q.query, start=start, end=end, tz_offset_minutes=q.tz_offset_minutes)
        # Content terms in the query never match a run private to someone else.
        p.viewer_id = str(user.id)
        p.folder_report_ids = await readable_reports(db, organization, user, scope.data_source_ids)
        assoc = execution_links()
        try:
            parsed = diagnosis_service._parse(q.query)
        except Exception as exc:
            # The parser's suggestions ride along, so the query can be fixed.
            detail = getattr(exc, "detail", None) or {}
            hint = f" Did you mean: {', '.join(detail['suggestions'])}?" if detail.get("suggestions") else ""
            if detail.get("code") == "bad_query":
                raise ValueError(f"Query error: {detail.get('message') or exc}.{hint} Fix the query and run it again.") from exc
            raise
        p.decision_detail = await may_see_decision_detail(db, user, organization)
        ctx = diagnosis_service._ctx(p)
        ctx.chat_source = True
        # A plain list: monitoring rows follow the agent scope alone (the
        # author exemption of the console views does not widen what a query
        # can read, so its access stays within the reader's scope).
        scope_ids = None if scope.is_org_wide else list(scope.data_source_ids)
        ctx.scope_ids = scope_ids
        base = diagnosis_service._base_where(str(organization.id), scope_ids, p, parsed.ast)
        if not scope.is_org_wide:
            # Whole reports only: results are revalidated per contributing
            # report (bow_source_access.can_read), which cannot admit part of one.
            from app.services.folder_monitoring import reports_in_scope
            base.append(AE.report_id.in_(reports_in_scope(scope_ids)))
        from app.services.bow_source_access import visible_reports_clause
        base.append(await visible_reports_clause(db, organization.id, user))
        admitted = _current_report_opt_in(parsed.ast, str(exclude_report_id)) if exclude_report_id else None
        if admitted is not None:
            from sqlalchemy import or_
            base.append(or_(AE.report_id.is_(None), AE.report_id != str(exclude_report_id), *admitted))
        # Runs the rollup has not indexed yet are answered like runs still in
        # progress: included, with empty rollup columns. Indexing never blocks a
        # query; the scheduled sweep (diagnosis/sweep.py) bounds how long a run
        # can stay unindexed.
        await _search_full_results(db, base, parsed.ast, ctx, q.dataset)
        agentless_notes = await _agentless_notices(db, base, parsed.ast)
        clause = compile_query(parsed.ast, ctx)
        if clause is not None:
            base.append(clause)
        source_reports = (await db.execute(diagnosis_service._from(select(AE.report_id))
            .where(*base, AE.report_id.isnot(None)).distinct().limit(MAX_ROWS + 1))).scalars().all()
        if len(source_reports) > MAX_ROWS:
            raise ValueError("Query spans too many reports; narrow the time window")
        fields = dict(DATASET_FIELDS[q.dataset])
        from sqlalchemy import type_coerce
        if q.dataset == "judge_checks" and not ctx.decision_detail:
            # What an organization's own question found beyond "a problem" is for its authors.
            for name in ("result", "probability", "cause", "call_id"):
                fields[name] = type_coerce(case((RunJudgeCheck.source != "builtin", null()), else_=fields[name]),
                                           fields[name].type)
        if "output_preview" in fields and not ctx.decision_detail:
            # An organization's own checks: the summary quotes the questions.
            fields["output_preview"] = case(
                (and_(TE.kind == "decision", TE.tool_action == DECISION_CUSTOM), None), else_=fields["output_preview"])
        from app.services.private_content import hidden_clause
        withheld = hidden_clause(str(user.id))
        for name in CONTENT_COLUMNS[q.dataset]:
            fields[name] = type_coerce(case((withheld, null()), else_=fields[name]), fields[name].type)
        raw_status = TE.status if q.dataset == "tool_calls" else AE.status
        status = case((raw_status == "completed", "success"), else_=raw_status)
        if q.dataset != "tool_calls":
            status = case((stale_clause(ctx), "stale"), else_=status)
        fields["status"] = status
        fields["agent_id"], fields["agent_name"] = DataSource.id, DataSource.name
        dialect = db.get_bind().dialect.name
        bucket_time = TE.created_at if q.dataset == "tool_calls" else AE.created_at
        shifted = bucket_time + func.make_interval(0, 0, 0, 0, 0, q.tz_offset_minutes) if dialect == "postgresql" else None
        for gran, fmt in (("day", "%Y-%m-%d"), ("hour", "%Y-%m-%dT%H:00:00"), ("week", "%Y-%W")):
            fields[gran] = func.date_trunc(gran, shifted) if shifted is not None else func.strftime(fmt, bucket_time, f"{q.tz_offset_minutes} minutes")
        if dialect != "postgresql":
            local_time = func.datetime(bucket_time, f"{q.tz_offset_minutes} minutes")
            days_since_monday = (cast(func.strftime("%w", local_time), Integer) + 6) % 7
            fields["week"] = func.date(local_time, func.printf("-%d days", days_since_monday))
        # Use portable, stable text buckets rather than driver-dependent datetime objects.
        elif shifted is not None:
            for gran, fmt in (("day", "YYYY-MM-DD"), ("hour", 'YYYY-MM-DD"T"HH24:00:00'), ("week", "YYYY-MM-DD")):
                fields[gran] = func.to_char(func.date_trunc(gran, shifted), fmt)
        requested = q.group_by if q.metrics else (q.columns or DEFAULT_COLUMNS[q.dataset])
        list_fields = {"agent_ids", "agent_names"} if q.dataset == "runs" and not q.metrics else set()
        derived = DERIVED[q.dataset] & set(requested)
        if derived and q.metrics:
            raise ValueError(f"{', '.join(sorted(derived))}: row columns; they cannot be grouped or aggregated")
        if any(m.field in DERIVED[q.dataset] for m in q.metrics):
            raise ValueError("Derived row columns cannot be aggregated")
        list_fields = list_fields | derived
        if "output" in derived and not any(
                t["t"] == "term" and t["field"] in OUTPUT_NAMING_FIELDS and t["op"] in ("eq", "any")
                for t in top_level_terms(parsed.ast)):
            raise ValueError("output is a call's full result, read per call: add call_id:<id>, step_id:<id> or "
                             "run_id:<id> to query (find the ids first with output_preview)")
        unknown = set(requested) - set(fields) - list_fields
        if q.metrics and (ROW_ONLY & set(requested) or any(m.field in ROW_ONLY for m in q.metrics)):
            raise ValueError("code is a row column; it cannot be grouped or aggregated")
        if unknown:
            available = sorted(set(fields) | (DERIVED[q.dataset]) | ({"agent_ids", "agent_names"} if q.dataset == "runs" else set()))
            raise ValueError(f"Unknown {q.dataset} columns: {', '.join(sorted(unknown))}. "
                             f"Available: {', '.join(available)}")
        if len(set(requested)) != len(requested):
            raise ValueError("Duplicate columns are not supported")
        columns = [fields[k].label(k) for k in requested if k not in list_fields]
        outputs = {k: fields[k] for k in requested if k in fields}
        for metric in q.metrics:
            if metric.name in outputs:
                raise ValueError("Metric names must be unique and different from grouping fields")
            if metric.op == "count":
                if metric.field is not None:
                    raise ValueError("count counts rows; use count_distinct for a field")
                expr = func.count()
            else:
                if metric.field not in fields:
                    raise ValueError("Unknown metric field")
                if metric.op in ("sum", "avg") and metric.field not in NUMERIC:
                    raise ValueError("sum/avg require a numeric field")
                expr = (func.count(func.distinct(fields[metric.field])) if metric.op == "count_distinct"
                        else getattr(func, metric.op)(fields[metric.field]))
            outputs[metric.name] = expr
            columns.append(expr.label(metric.name))
        # Include report identity internally to materialize list-valued agent columns.
        internal_run = bool(list_fields.intersection(requested)) and "run_id" not in requested
        if internal_run:
            columns.append(AE.id.label("_run_id"))
        if q.dataset == "tool_calls" and derived:
            columns.append(TE.id.label("_call_id"))
        if q.dataset == "judge_checks" and derived:
            columns.append(RunJudgeCheck.id.label("_check_id"))
        if "output" in derived:
            columns += [TE.created_step_id.label("_out_step_id"), AE.report_id.label("_out_report_id")]
        with_code = "code" in requested
        if with_code:
            # Identity of the step and its conversation, to withhold code per reader.
            columns += [TE.created_step_id.label("_code_step_id"), AE.report_id.label("_code_report_id")]
        stmt = diagnosis_service._from(select(*columns)).where(*base)
        if q.dataset == "tool_calls":
            stmt = stmt.join(TE, TE.agent_execution_id == AE.id).where(*tool_match_conditions(parsed.ast, ctx))
        elif q.dataset == "judge_checks":
            stmt = (stmt.join(RunJudgeCheck, RunJudgeCheck.agent_execution_id == AE.id)
                    .where(*check_match_conditions(parsed.ast)))
        if with_code:
            stmt = stmt.outerjoin(Step, Step.id == TE.created_step_id)
        expanded = any(k in ("agent_id", "agent_name") for k in requested) or any(m.field in ("agent_id", "agent_name") for m in q.metrics)
        if expanded:
            stmt = stmt.outerjoin(assoc, assoc.c.execution_id == AE.id).outerjoin(DataSource, DataSource.id == assoc.c.data_source_id)
        if q.metrics:
            stmt = stmt.group_by(*[fields[k] for k in q.group_by]) if q.group_by else stmt
        for sort in q.sort:
            if sort.field not in outputs:
                raise ValueError("Sort fields must be included in the result")
            stmt = stmt.order_by(getattr(outputs[sort.field], sort.direction)())
        if not q.metrics:
            stmt = stmt.order_by(AE.created_at.desc(), AE.id.desc())
            if q.dataset == "tool_calls":
                # Calls in the order they ran (the id is a random uuid).
                stmt = stmt.order_by(func.coalesce(TE.started_at, TE.created_at), TE.action_index, TE.created_at, TE.id)
            elif q.dataset == "judge_checks":
                stmt = stmt.order_by(RunJudgeCheck.check_key)
        cap = MAX_GROUPS if q.metrics else MAX_ROWS
        if q.limit and q.limit > cap:
            raise ValueError(f"Maximum result size is {cap}")
        records = [dict(row) for row in (await db.execute(stmt.limit((q.limit or cap) + 1))).mappings()]
        if not q.limit and len(records) > cap:
            raise ValueError(f"Result exceeds {cap} rows; narrow the query, aggregate, or request an explicit limit")
        if q.limit:
            records = records[:q.limit]
        if "output" in derived and len(records) > MAX_OUTPUT_ROWS:
            raise ValueError(f"output is read per call: this query returns {len(records)} calls; name at most "
                             f"{MAX_OUTPUT_ROWS} (call_id:<id> ...), or drop output and read output_preview")
        if q.dataset == "judge_checks":
            fill_notes = []
            if derived and records:
                await _fill_checks(db, derived, records, str(user.id), ctx.decision_detail)
        else:
            fill_notes = await _fill_derived(db, q.dataset, derived, records, viewer_id=str(user.id)) if derived else []
        if "output" in derived:
            await _fill_output(db, organization, user, records, ctx.decision_detail)
        if (list_fields - derived).intersection(requested):
            run_ids = {r.get("run_id", r.get("_run_id")) for r in records}
            agents = {}
            for rid, aid, name in (await db.execute(select(assoc.c.execution_id, DataSource.id, DataSource.name)
                .join(DataSource, DataSource.id == assoc.c.data_source_id)
                .where(assoc.c.execution_id.in_(run_ids)).order_by(DataSource.name, DataSource.id))):
                agents.setdefault(rid, []).append((str(aid), name))
            for row in records:
                values = agents.get(row.get("run_id", row.get("_run_id")), [])
                if "agent_ids" in requested:
                    row["agent_ids"] = [v[0] for v in values]
                if "agent_names" in requested:
                    row["agent_names"] = [v[1] for v in values]
        for row in records:
            row.pop("_run_id", None)
            row.pop("_call_id", None)
            row.pop("_check_id", None)
            for preview in ("args_preview", "output_preview"):
                if row.get(preview):
                    row[preview] = row[preview][:500]
        if with_code:
            await _redact_code(db, user, records)
        names = requested + [m.name for m in q.metrics]
        df = pd.DataFrame(records, columns=names)
        # The typed source owns numeric normalization, including all-null and
        # empty results, so generated code can use aggregates directly.
        for name in (set(names) & NUMERIC) | {m.name for m in q.metrics}:
            df[name] = pd.to_numeric(df[name])
        df.attrs["bow_source"] = {"version": 1, "source_id": "builtin:bow", "organization_id": str(organization.id),
            "report_ids": [str(r) for r in source_reports],
            "scope_ids": await _contributing_agents(db, base, scope_ids),
            "principal_id": str(user.id),
            "shareable": is_shareable(q.dataset, requested, q.metrics), "request": q.model_dump(mode="json"),
            "start": start.isoformat() + "Z", "end": end.isoformat() + "Z", "complete": True}
        notices = _query_notices(q, parsed.ast) + fill_notes + agentless_notes
        if not records:
            notices += _empty_notices(parsed.ast, start, end)
            notices += await _unknown_agent_notices(db, organization, scope_ids, parsed.ast)
        if notices:
            # code_execution.QUERY_NOTICE_ATTR: printed beside the code's output.
            df.attrs["bow_notice"] = " ".join(notices)
        return df
