"""
Message Context Builder - Ports proven logic from agent._build_messages_context()
"""
import json
import logging
from app.ai.context.artifact_digest import ARTIFACT_DIGEST_TOOLS, digest_artifact
from app.ai.context.hidden_data import hide_data_for_replay
from app.ai.context.tool_time import tool_time_suffix
from types import SimpleNamespace
from typing import Optional, List, Dict, Any

from sqlalchemy import and_, bindparam, func, null, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.models.completion import Completion
from app.models.widget import Widget
from app.models.step import Step
from app.ai.context.sections.messages_section import MessagesSection, MessageItem
from app.models.entity import Entity
from app.models.mention import Mention, MentionType
from app.models.file import File
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.ee.encryption import envelope_marker_sql
from app.models.tool_execution import ToolExecution
from app.models.agent_execution import AgentExecution
from app.ai.context.session_events import (
    EVENT_ROLE,
    is_event_kind_llm_visible,
    is_event_kind_durable,
)
from app.ai.context.summary_write_through import (
    TERMINAL_TOOL_EXECUTION_STATUSES,
    persist_tool_context_projections,
)
from app.ai.persisted_summary import (
    TOOL_CONTEXT_KIND_FIELD,
    TOOL_CONTEXT_OBSERVATION_KIND,
    _clamp_row,
    build_tool_context_summary,
    tool_context_for_replay,
)


logger = logging.getLogger(__name__)

_COMPACTION_OBSERVATION_MAX_CHARS_PER_TOOL = 3_000
_COMPACTION_OBSERVATION_MAX_CHARS_TOTAL = 24_000

# On artifact_chat threads (the dashboard bubble and app conversations) a
# follow-up turn sees the rows behind its earlier answer, not just the first
# one: at most this many whole rows, within this many JSON characters. Every
# other report keeps the single-row history.
HISTORY_RESULT_ROWS_ARTIFACT_CHAT = 10
HISTORY_RESULT_ROWS_MAX_CHARS = 2000


async def _planner_reasoning_by_decision(db: AsyncSession, blocks) -> Dict[str, str]:
    """The planner's own reasoning, keyed by plan decision id.

    A block's ``reasoning`` column is display text: while a tool runs, its
    own model's reasoning is appended there (create_data's code generator
    streams into the calling block, agent_v2._coder_reasoning_callback). That
    text is the tool's, written to the tool's instructions ("output only the
    generate_df function"). Read back as the planner's thinking, it made a
    model that reasons out loud answer with the function instead of calling
    the next tool. The decision row keeps only the planner's reasoning."""
    from app.models.plan_decision import PlanDecision
    ids = sorted({str(b.plan_decision_id) for b in blocks if getattr(b, "plan_decision_id", None)})
    if not ids:
        return {}
    try:
        rows = await db.execute(
            select(PlanDecision.id, PlanDecision.reasoning).where(PlanDecision.id.in_(ids))
        )
        return {str(i): (r or "") for i, r in rows.all()}
    except Exception:
        return {}


def _block_thinking(block, decision_reasoning: Dict[str, str], seen_decisions: set) -> str:
    """The planner reasoning to show for one block, once per decision. A
    block without a saved decision keeps its own text (nothing else wrote
    to it)."""
    decision_id = getattr(block, "plan_decision_id", None)
    if decision_id and str(decision_id) in decision_reasoning:
        if str(decision_id) in seen_decisions:
            return ""
        seen_decisions.add(str(decision_id))
        return decision_reasoning[str(decision_id)].strip()
    return (getattr(block, "reasoning", None) or "").strip()


def _rows_json(rows: list) -> str:
    """Rows as the prompt shows them (durable_transcript renders the same way)."""
    return json.dumps(rows, default=str, ensure_ascii=False, separators=(",", ":"))


def _history_rows(rows: Any, max_rows: int) -> list:
    """The first ``max_rows`` whole rows whose rendered JSON fits the
    character budget. Trailing rows are dropped; a row is never cut."""
    if not isinstance(rows, list):
        return []
    kept = list(rows[:max_rows])
    while kept and len(_rows_json(kept)) > HISTORY_RESULT_ROWS_MAX_CHARS:
        kept.pop()
    return kept


def _preview_history_rows(projection: Any, max_rows: int) -> list:
    """Clamped, budgeted rows from a create_data projection's data_preview."""
    preview = projection.get("data_preview") if isinstance(projection, dict) else None
    rows = preview.get("rows") if isinstance(preview, dict) else None
    if not isinstance(rows, list):
        return []
    return _history_rows([_clamp_row(row) for row in rows], max_rows)


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return value
    return value


def _compaction_observation_text(tool_execution: Any, allow_llm_see_data: bool = True) -> str:
    """Bound the exact observation for the background rolling summarizer.

    Only new, explicitly tagged snapshots qualify. Historical result
    projections and row-heavy specialized summaries keep their existing
    digest paths, so this cannot rehydrate raw canonical result payloads.
    Observations captured while data was visible are hidden once it is not.
    """
    summary = getattr(tool_execution, "context_summary_json", None)
    if not (
        isinstance(summary, dict)
        and summary.get(TOOL_CONTEXT_KIND_FIELD)
        == TOOL_CONTEXT_OBSERVATION_KIND
    ):
        return ""
    observation = tool_context_for_replay(summary)
    if not isinstance(observation, dict):
        return ""
    if not allow_llm_see_data:
        observation = hide_data_for_replay(observation, getattr(tool_execution, "tool_name", None))
    try:
        rendered = json.dumps(
            observation,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    except Exception:
        rendered = str(observation)
    if len(rendered) > _COMPACTION_OBSERVATION_MAX_CHARS_PER_TOOL:
        rendered = (
            rendered[: _COMPACTION_OBSERVATION_MAX_CHARS_PER_TOOL - 1]
            + "…"
        )
    return rendered


def _is_postgres_session(db: AsyncSession) -> bool:
    try:
        return db.get_bind().dialect.name == "postgresql"
    except Exception:
        return False


def _digest_data_result(
    rj: dict,
    allow_llm_see_data: bool,
    *,
    applied_params: dict | None = None,
    max_rows: int = 1,
) -> str:
    """One history digest for every tool whose result carries a
    ``data_preview`` (create_data, describe_entity): shape, column names,
    chart type, viz id, the top row (or, with ``max_rows`` > 1, the first
    rows within ``HISTORY_RESULT_ROWS_MAX_CHARS``) when data may be shown,
    and — for parameterized results — the values it ran with, so a later turn
    can reuse the result instead of reading or rebuilding it."""
    if not isinstance(rj, dict):
        return ""
    preview = rj.get('data_preview') or {}
    stats = rj.get('stats') or {}
    data_obj = rj.get('data') or {}
    columns = preview.get('columns') or data_obj.get('columns', []) or []
    rows = data_obj.get('rows', []) or []
    preview_rows = preview.get('rows') or []
    col_names = [
        (c.get('field') or c.get('headerName'))
        for c in columns
        if isinstance(c, dict) and (c.get('field') or c.get('headerName'))
    ]
    row_count = (
        stats.get('total_rows')
        or preview.get('row_count')
        or len(rows)
        or len(preview_rows)
    )
    parts = [f"{row_count} rows × {len(col_names)} cols"]
    if col_names:
        head_cols = ", ".join(col_names[:10])
        parts.append(f"cols: {head_cols}{'…' if len(col_names) > 10 else ''}")
    if applied_params:
        try:
            parts.append("params: " + ", ".join(f"{k}={v!r}" for k, v in applied_params.items()))
        except Exception:
            pass
    try:
        dm = rj.get('data_model') or {}
        dm_type = str(dm.get('type') or '').strip()
        if dm_type and dm_type != 'table':
            parts.append(f"chart: {dm_type}")
    except Exception:
        pass
    try:
        viz_ids = rj.get('created_visualization_ids') or []
        if viz_ids:
            parts.append(f"viz_id: {viz_ids[0]}")
    except Exception:
        pass
    if allow_llm_see_data and max_rows > 1:
        shown = _history_rows(preview_rows or rows, max_rows)
        if shown:
            try:
                parts.append(f"rows (first {len(shown)} of {row_count}): {_rows_json(shown)}")
                return "; ".join(parts)
            except Exception:
                pass
    if allow_llm_see_data:
        sample_row = preview_rows[0] if preview_rows else (rows[0] if rows else None)
        if sample_row:
            try:
                parts.append(f"top row: {json.dumps(sample_row)}")
            except Exception:
                pass
    return "; ".join(parts)


def _digest_read_query(tool_execution) -> str:
    """Render referenceable read_query metadata without its full data rows.

    Current read_query outputs are nested under ``result_json.results``;
    older persisted rows may use the legacy top-level shape. Normalize both so
    history retains the query/viz ids and bounded preview dimensions.
    """
    rj = tool_execution.result_json or {}
    if not isinstance(rj, dict):
        return ""
    nested = rj.get("results")
    results = nested if isinstance(nested, list) else [rj]
    rendered: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        parts: list[str] = []
        if item.get("title"):
            parts.append(f"query: {item.get('title')}")
        if item.get("query_id"):
            parts.append(f"query_id: {item.get('query_id')}")
        if item.get("visualization_id"):
            parts.append(f"viz_id: {item.get('visualization_id')}")
        preview = item.get("data_preview") or {}
        if isinstance(preview, dict) and (preview.get("rows") or preview.get("row_count") is not None):
            row_count = preview.get("row_count")
            if row_count is None:
                row_count = len(preview.get("rows") or [])
            columns = preview.get("columns") or []
            column_names = [
                (column.get("field") or column.get("headerName"))
                for column in columns
                if isinstance(column, dict) and (column.get("field") or column.get("headerName"))
            ]
            parts.append(f"{row_count} rows × {len(column_names)} cols")
        if parts:
            rendered.append("; ".join(parts))
    return " | ".join(rendered)


def _digest_knowledge_tool(tool_execution) -> str:
    """Build a tight one-line digest for knowledge-harness instruction tools.

    Returns an empty string when the tool isn't one of the knowledge tools so
    callers can fall through to the next elif.
    """
    name = tool_execution.tool_name
    rj = tool_execution.result_json or {}
    if name == 'search_instructions':
        # Never dump full text — ids + titles only, capped at 5.
        try:
            obs = rj.get('observation') or {}
            arts = (obs.get('artifacts') or [])
            items = arts[0].get('items', []) if arts else []
        except Exception:
            items = []
        total = rj.get('total') if isinstance(rj.get('total'), int) else len(items)
        hits = []
        for it in items[:5]:
            hits.append(f"{it.get('id','?')}:{(it.get('title') or '').strip()[:60]}")
        more = f" (+{len(items)-5} more)" if len(items) > 5 else ""
        return f"found {total} — [{'; '.join(hits)}]{more}" if hits else f"found {total}"
    if name == 'create_instruction':
        parts = []
        if rj.get('title'):
            parts.append(f"title: {rj.get('title')}")
        if rj.get('instruction_id'):
            parts.append(f"instruction_id: {rj.get('instruction_id')}")
        if rj.get('build_id'):
            parts.append(f"build_id: {rj.get('build_id')}")
        if rj.get('rejected_reason'):
            parts.append(f"rejected: {rj.get('rejected_reason')}")
        return "; ".join(parts)
    if name == 'edit_instruction':
        parts = []
        if rj.get('title'):
            parts.append(f"title: {rj.get('title')}")
        if rj.get('instruction_id'):
            parts.append(f"instruction_id: {rj.get('instruction_id')}")
        if rj.get('version_number'):
            parts.append(f"v{rj.get('version_number')}")
        if rj.get('build_id'):
            parts.append(f"build_id: {rj.get('build_id')}")
        return "; ".join(parts)
    return ""


EVAL_TOOL_NAMES = (
    'search_evals', 'create_eval', 'edit_eval', 'run_eval',
    'get_eval_run', 'get_eval_runs', 'stop_eval_run',
    'list_eval_suites', 'move_evals',
)


def _digest_eval_tool(tool_execution) -> str:
    """Digest for eval tools (see EVAL_TOOL_NAMES).

    Returns empty string when the tool isn't one of these so callers can
    fall through to the next elif.
    """
    name = tool_execution.tool_name
    if name not in EVAL_TOOL_NAMES:
        return ""
    rj = tool_execution.result_json or {}
    # ``result_json`` IS the tool's output dict (persisted directly, same
    # convention as create_data / create_instruction), not a {"output": ...}
    # wrapper. Reading a non-existent "output" key made every eval digest
    # empty, so ids (case_id / run_id) never reached the next turn — the agent
    # would re-search and re-create instead of running the case it just made.
    output = rj if isinstance(rj, dict) else {}

    if name == 'search_evals':
        items = output.get('items') or []
        total = output.get('total') if isinstance(output.get('total'), int) else len(items)
        hits = []
        for it in items[:5]:
            hits.append(f"{it.get('id','?')}:{(it.get('name') or '').strip()[:60]}({it.get('status','?')})")
        more = f" (+{len(items)-5} more)" if len(items) > 5 else ""
        return f"found {total} — [{'; '.join(hits)}]{more}" if hits else f"found {total}"

    if name == 'create_eval':
        if output.get('success') is False:
            reason = output.get('rejected_reason') or output.get('message') or 'unknown'
            return f"rejected: {reason}"
        parts = []
        if output.get('case_id'):
            parts.append(f"id: {output.get('case_id')}")
        if output.get('name'):
            parts.append(f"name: {output.get('name')}")
        if output.get('suite_name'):
            parts.append(f"suite: {output.get('suite_name')}")
        if output.get('status'):
            parts.append(f"status={output.get('status')}")
        if output.get('auto_generated'):
            parts.append("auto=true")
        return "; ".join(parts)

    if name in ('run_eval', 'get_eval_run'):
        if output.get('rejected_reason'):
            return f"rejected: {output.get('rejected_reason')}"
        parts = []
        if output.get('run_id'):
            parts.append(f"run_id: {output.get('run_id')}")
        if output.get('status'):
            parts.append(f"status={output.get('status')}")
        if output.get('detached'):
            parts.append("detached (results arrive via wake-up / get_eval_run)")
        if output.get('deduped'):
            parts.append("deduped (reused already-running run)")
        passed = output.get('passed', 0)
        failed = output.get('failed', 0)
        total = output.get('total', 0)
        unchecked = output.get('unchecked', 0)
        parts.append(f"{passed}/{total} pass, {failed} fail" + (f", {unchecked} without checks" if unchecked else ""))
        results = output.get('results') or []
        failed_cases = [r for r in results if r.get('status') in ('fail', 'error')]
        if failed_cases:
            shown = []
            for r in failed_cases[:3]:
                label = r.get('case_name') or r.get('case_id') or '?'
                reason = r.get('failure_reason')
                if reason:
                    shown.append(f"{label}: {str(reason)[:80]}")
                else:
                    shown.append(label)
            entry = "failed: [" + "; ".join(shown) + "]"
            if len(failed_cases) > 3:
                entry += f" +{len(failed_cases)-3}"
            parts.append(entry)
        compare = output.get('compare') if name == 'get_eval_run' else None
        if isinstance(compare, dict) and isinstance(compare.get('summary'), dict):
            cs = compare['summary']
            parts.append(f"vs prev: {cs.get('fixed', 0)} fixed, {cs.get('regressed', 0)} regressed")
        return "; ".join(parts)

    if name == 'get_eval_runs':
        items = output.get('items') or []
        shown = []
        for it in items[:5]:
            shown.append(
                f"{it.get('run_id', '?')}:{it.get('status', '?')}"
                f"({it.get('passed', 0)}/{it.get('total', 0)} pass"
                + (f", {it['unchecked']} without checks)" if it.get('unchecked') else ")")
            )
        more = f" (+{len(items)-5} more)" if len(items) > 5 else ""
        return f"{len(items)} run(s) — [{'; '.join(shown)}]{more}" if shown else "0 runs"

    if name == 'list_eval_suites':
        items = output.get('items') or []
        total = output.get('total') if isinstance(output.get('total'), int) else len(items)
        shown = [
            f"{it.get('id','?')}:{(it.get('name') or '').strip()[:40]}({it.get('case_count', 0)})"
            for it in items[:8]
        ]
        more = f" (+{len(items)-8} more)" if len(items) > 8 else ""
        return f"{total} suite(s) — [{'; '.join(shown)}]{more}" if shown else f"{total} suite(s)"

    if name == 'move_evals':
        if output.get('success') is False and not output.get('suite_id'):
            reason = output.get('rejected_reason') or output.get('message') or 'unknown'
            cands = output.get('candidates') or []
            if cands:
                reason += " — candidates: " + "; ".join(f"{c.get('id','?')}:{c.get('name','')}" for c in cands[:5])
            return f"rejected: {reason}"
        parts = [f"suite: {output.get('suite_id','?')}:{output.get('suite_name','')}"]
        if output.get('created_suite'):
            parts.append("created")
        parts.append(f"moved {len(output.get('moved') or [])}")
        if output.get('unchanged'):
            parts.append(f"already there {len(output.get('unchanged'))}")
        rej = output.get('rejected') or []
        if rej:
            parts.append("not moved: [" + "; ".join(f"{r.get('case_id','?')}: {r.get('reason','?')}" for r in rej[:5]) + "]")
        return "; ".join(parts)

    if name == 'edit_eval':
        if output.get('success') is False:
            return f"rejected: {output.get('rejected_reason') or output.get('message') or 'unknown'}"
        parts = []
        if output.get('case_id'):
            parts.append(f"id: {output.get('case_id')}")
        if output.get('name'):
            parts.append(f"name: {output.get('name')}")
        if output.get('status'):
            parts.append(f"status={output.get('status')}")
        if output.get('changed_fields'):
            parts.append(f"changed: {', '.join(output.get('changed_fields') or [])}")
        return "; ".join(parts)

    if name == 'stop_eval_run':
        if output.get('success') is False:
            return f"rejected: {output.get('rejected_reason') or output.get('message') or 'unknown'}"
        return f"run_id: {output.get('run_id')}; status={output.get('status')}"

    return ""


SUB_AGENT_TOOL_NAMES = ("delegate", "read_sub_agent", "stop_sub_agent", "message_sub_agent")


def _not_sub_agent_child(stmt):
    """Keep sub-agent children out of the parent's history.

    A child runs on hidden completions of the same report
    (trigger_source='sub_agent', docs/design/sub-agents.md A3); its goal prompt
    and in-flight tool calls are not the parent's conversation, and a live
    run showed the parent reading the children's pending calls as its own
    "outcome_unknown" results. NULL-safe: trigger_source is NULL on
    ordinary rows."""
    return stmt.filter(
        (Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent")
    )


def _digest_sub_agent_tool(tool_execution) -> str:
    """One-line handle for a sub-agent tool call. `delegate` reads the record the
    wave tracker wrote back onto the row when the child finished (result_json
    = receipt + record); until then it reads as running. The full records
    live in the fan-in turn's hidden prompt, so this stays a handle."""
    rj = tool_execution.result_json if isinstance(tool_execution.result_json, dict) else {}
    name = tool_execution.tool_name
    if name == "delegate":
        sid = rj.get("sub_agent_id")
        if not sid:
            return f"refused: {rj.get('refused') or 'not started'}"
        rec = rj.get("record") if isinstance(rj.get("record"), dict) else {}
        status = rj.get("status") or "running"
        bits = [f"sub_agent {sid}", f"\"{(rj.get('title') or '')[:60]}\""]
        if rec.get("outcome"):
            conf = rec.get("confidence")
            bits.append(f"{rec['outcome']}" + (f" ({conf})" if conf is not None else ""))
        else:
            bits.append(status)
        if rj.get("steps_used") is not None:
            bits.append(f"{rj['steps_used']} steps")
        if rec.get("summary"):
            bits.append(str(rec["summary"])[:160])
        return " — ".join(bits)
    if name == "read_sub_agent":
        bits = [f"sub_agent {rj.get('sub_agent_id')}", f"\"{(rj.get('title') or '')[:60]}\"", str(rj.get("status") or "")]
        rec = rj.get("record") if isinstance(rj.get("record"), dict) else {}
        if rec.get("outcome"):
            bits.append(f"{rec['outcome']} ({rec.get('confidence')})")
        elif rj.get("steps_used") is not None:
            bits.append(f"{rj['steps_used']} steps")
        return " — ".join(b for b in bits if b)
    if name == "message_sub_agent":
        return f"message {rj.get('message_id')} to {rj.get('recipient')} — {rj.get('status')} — {str(rj.get('body') or '')[:300]}"
    if name == "stop_sub_agent":
        return f"sub_agent {rj.get('sub_agent_id')} → {rj.get('status')}"
    return ""


def _digest_web_search(tool_execution) -> str:
    """Digest for native (provider-executed) web search.

    Summarizes what was searched and what came back so later turns have the
    context. arguments_json carries the query/queries; result_json carries the
    turn's cited sources (attached to the last search of the turn) or none.
    Returns "" for other tools so callers fall through.
    """
    if getattr(tool_execution, 'tool_name', None) != 'web_search':
        return ""
    # Some callers (e.g. token estimation) pass lightweight projections that may
    # not carry every column — read defensively.
    args = getattr(tool_execution, 'arguments_json', None) or {}
    rj = getattr(tool_execution, 'result_json', None) or {}
    if not isinstance(args, dict):
        args = {}
    if not isinstance(rj, dict):
        rj = {}
    queries = args.get('queries') or ([args.get('query')] if args.get('query') else [])
    queries = [q for q in queries if q]
    parts = []
    if queries:
        head = f'"{str(queries[0])[:80]}"'
        if len(queries) > 1:
            head += f" (+{len(queries)-1} more)"
        parts.append(head)
    sources = rj.get('sources') or []
    if isinstance(sources, list) and sources:
        titles = "; ".join((s.get('title') or s.get('url') or '')[:50] for s in sources[:3] if isinstance(s, dict))
        more = f" (+{len(sources)-3} more)" if len(sources) > 3 else ""
        parts.append(f"{len(sources)} sources: {titles}{more}")
    elif getattr(tool_execution, 'status', None) not in ('success', 'completed'):
        parts.append("failed")
    return "web search " + " — ".join(parts) if parts else ""


def _mcp_policy_action_parts(rj: dict, obs: dict) -> list:
    """Digest the policy outcome of an execute_mcp call — especially the USER's
    decision on an 'ask' approval — so the planner remembers it across turns
    and doesn't re-attempt calls the user already declined.
    """
    parts = []
    approval = rj.get('approval') or obs.get('approval')
    if isinstance(approval, dict):
        if approval.get('timed_out'):
            parts.append("user approval timed out (not granted)")
        elif approval.get('approved'):
            parts.append(
                "user approved this call"
                + (" and saved 'always allow' for this tool" if approval.get('remember') else "")
            )
        elif approval.get('remember'):
            parts.append(
                "USER DECLINED this call and saved 'always deny' for this tool — do not retry it"
            )
        else:
            # Deny ONCE is scoped to that turn. Digesting it as an absolute
            # "do not retry" made the planner refuse the tool forever, deflecting
            # every later explicit request into clarifying-question loops.
            parts.append(
                "user declined this call at the time (deny once) — don't retry it "
                "unprompted, but if the user explicitly asks for it again, call it "
                "(they will get a new approval prompt)"
            )
    verdict = rj.get('policy_verdict') or obs.get('policy_verdict')
    if isinstance(verdict, dict) and not approval:
        outcome = "approved" if verdict.get('approved') else "declined"
        reason = str(verdict.get('reason') or '')[:200]
        parts.append(f"auto policy review {outcome}" + (f": {reason}" if reason else ""))
    blocked = rj.get('blocked_by_policy') or obs.get('blocked_by_policy')
    if blocked == 'deny':
        parts.append("blocked by admin policy (deny) — this tool is not available")
    return parts


def _digest_generate_image(tool_execution) -> str:
    """Digest for generate_image so a generated image stays referenceable on later
    turns — surfaces the file_id + prompt inline where the tool ran (the image is
    also a report file, so it appears in <files> and can be read with read_file),
    and reminds the planner it can embed it via create_artifact/edit_artifact."""
    rj = getattr(tool_execution, 'result_json', None) or {}
    obs = rj.get('observation') or rj
    if rj.get('success') is False or obs.get('success') is False:
        err = rj.get('error_message') or obs.get('summary') or 'failed'
        return f"failed: {str(err)[:80]}"
    fid = rj.get('file_id') or obs.get('file_id')
    if not fid:
        return ""
    parts = []
    fname = rj.get('filename') or obs.get('filename')
    if fname:
        parts.append(f"image: {fname}")
    parts.append(f"file_id: {fid}")
    prompt = rj.get('revised_prompt') or obs.get('revised_prompt')
    if prompt:
        parts.append(f"prompt: {str(prompt)[:120]}")
    parts.append("embed with create_artifact/edit_artifact (file_ids), or view with read_file")
    return "; ".join(parts)


def _digest_execute_mcp(tool_execution) -> str:
    """Digest for execute_mcp so the planner sees WHAT it called, not just the result.

    Without the input (which MCP tool + arguments) the planner can't tell which
    calls it already tried and loops through variants — and a tool-level failure
    used to surface only as "Tool returned error: None". Include the called tool
    name, a compact argument echo, and the real error message on failure so the
    next turn can correct course instead of guessing. Returns "" for other tools.
    """
    if getattr(tool_execution, 'tool_name', None) != 'execute_mcp':
        return ""
    rj = tool_execution.result_json or {}
    obs = rj.get('observation') or rj
    args = getattr(tool_execution, 'arguments_json', None) or {}
    if not isinstance(args, dict):
        args = {}
    digest_parts = []
    # The model-authored intent label ("Searching Notion for churned
    # customers") — without it, later turns see only the mechanical tool name
    # and can't connect a past call to what the user is asking about now.
    title = args.get('title')
    if isinstance(title, str) and title.strip():
        digest_parts.append(title.strip()[:120])
    digest_parts.extend(_mcp_policy_action_parts(rj, obs))

    # Echo the call: which underlying MCP tool, with what arguments.
    called = args.get('tool_name')
    if called:
        call_str = f"called: {called}"
        tool_args = args.get('arguments')
        if tool_args is not None:
            try:
                args_str = json.dumps(tool_args, default=str)
            except Exception:
                args_str = str(tool_args)
            if len(args_str) > 300:
                args_str = args_str[:300] + '…'
            call_str += f"({args_str})"
        digest_parts.append(call_str)

    # Failure: surface the real error and mark it clearly so the planner adapts.
    failed = obs.get('success') is False or rj.get('success') is False
    if failed:
        err = obs.get('error_message') or rj.get('error_message') or obs.get('summary') or 'unknown error'
        digest_parts.append(f"FAILED: {str(err)[:300]}")
        # Surface the tool's valid argument names so a later turn corrects the
        # call instead of re-guessing (execute_mcp attaches input_schema on
        # failure).
        schema = obs.get('input_schema') or rj.get('input_schema')
        if isinstance(schema, dict):
            props = schema.get('properties') or {}
            if props:
                required = set(schema.get('required') or [])
                arg_list = ", ".join(f"{n}*" if n in required else n for n in props.keys())
                digest_parts.append(f"valid args: {{{arg_list}}}")
        return "; ".join(digest_parts)

    summary = obs.get('summary') or ''
    if summary:
        digest_parts.append(summary)
    ct = obs.get('content_type') or rj.get('content_type')
    if ct:
        digest_parts.append(f"type: {ct}")
    fid = obs.get('file_id') or rj.get('file_id')
    if fid:
        digest_parts.append(f"file_id: {fid}")
    rc = obs.get('row_count') or rj.get('row_count')
    if rc:
        digest_parts.append(f"{rc} rows")
    return "; ".join(digest_parts)


def _digest_excel_tool(tool_execution) -> str:
    """Digest for Excel bridge tools.

    Covers write_officejs_code, write_to_excel, read_excel_range, and
    read_excel_as_csv. Returns empty string when the tool isn't one of these
    so callers can fall through.

    Why: without this the planner sees only the generic result_summary
    (truncated to 60 chars), losing return_value/data — so multi-turn
    reasoning over Excel has to re-run every probe.
    """
    name = tool_execution.tool_name
    if name not in ('write_officejs_code', 'write_to_excel', 'read_excel_range', 'read_excel_as_csv'):
        return ""
    rj = tool_execution.result_json or {}
    parts: list[str] = []

    if name == 'write_officejs_code':
        args = getattr(tool_execution, 'arguments_json', None) or {}
        desc = args.get('description')
        if desc:
            parts.append(f"desc: {str(desc)[:80]}")
        if rj.get('success') is False:
            err = rj.get('error') or 'unknown error'
            parts.append(f"FAILED: {str(err)[:160]}")
            return "; ".join(parts)
        rv = rj.get('return_value')
        if rv is not None:
            try:
                rv_str = json.dumps(rv, default=str)
            except Exception:
                rv_str = str(rv)
            if len(rv_str) > 400:
                rv_str = rv_str[:400] + '…'
            parts.append(f"return_value: {rv_str}")
        ranges = rj.get('ranges_touched') or []
        if ranges:
            shown = ', '.join(str(r) for r in ranges[:5])
            if len(ranges) > 5:
                shown += f'… +{len(ranges) - 5}'
            parts.append(f"ranges: {shown}")
        return "; ".join(parts)

    if name == 'write_to_excel':
        if rj.get('success') is False:
            err = rj.get('error_message') or rj.get('error') or 'unknown error'
            return f"FAILED: {str(err)[:160]}"
        rc = rj.get('row_count')
        cc = rj.get('column_count')
        if rc is not None and cc is not None:
            return f"wrote {rc} rows × {cc} cols"
        return ""

    if name == 'read_excel_range':
        if rj.get('success') is False:
            err = rj.get('error') or 'unknown error'
            return f"FAILED: {str(err)[:160]}"
        ranges = rj.get('ranges') or []
        for r in ranges[:3]:
            addr = r.get('address', '?')
            rc = r.get('row_count', 0)
            cc = r.get('col_count', 0)
            parts.append(f"{addr} ({rc}×{cc})")
            vals = r.get('values')
            if vals is not None:
                try:
                    vs = json.dumps(vals, default=str)
                except Exception:
                    vs = str(vals)
                if len(vs) > 400:
                    vs = vs[:400] + '…'
                parts.append(f"values: {vs}")
        if len(ranges) > 3:
            parts.append(f"(+{len(ranges) - 3} more ranges)")
        if rj.get('truncated'):
            parts.append("TRUNCATED (cell_limit hit)")
        return "; ".join(parts)

    if name == 'read_excel_as_csv':
        if rj.get('success') is False:
            err = rj.get('error') or 'unknown error'
            return f"FAILED: {str(err)[:160]}"
        rc = rj.get('row_count')
        cc = rj.get('col_count')
        if rc is not None and cc is not None:
            parts.append(f"{rc}×{cc}")
        fid = rj.get('file_id')
        if fid:
            parts.append(f"file_id: {fid}")
        fname = rj.get('file_name')
        if fname:
            parts.append(f"file: {fname}")
        csv = rj.get('csv') or ''
        if csv:
            snippet = csv if len(csv) <= 500 else csv[:500] + '…'
            parts.append(f"csv:\n{snippet}")
        if rj.get('truncated'):
            parts.append("TRUNCATED")
        return "; ".join(parts)

    return ""


def _digest_scheduled_tool(tool_execution) -> str:
    """One-line digest for scheduled-task tools.

    Records in the conversation history what was scheduled / edited / cancelled
    (task id + cron), so the planner can dedupe new schedules and edit or cancel
    the right task on a follow-up turn. Returns an empty string for other tools so callers can
    fall through to the next elif. The active tasks themselves are listed in the
    <scheduled_tasks> context section.
    """
    name = tool_execution.tool_name
    rj = tool_execution.result_json or {}
    if name == 'create_scheduled_task':
        parts = []
        if rj.get('title'):
            parts.append(f"title: {rj.get('title')}")
        if rj.get('task_id'):
            parts.append(f"task_id: {rj.get('task_id')}")
        if rj.get('cron_schedule'):
            parts.append(f"cron: {rj.get('cron_schedule')}")
        if rj.get('error'):
            parts.append(f"error: {rj.get('error')}")
        return "; ".join(parts)
    if name in ('create_watch', 'edit_watch'):
        return "; ".join(f"{k}: {rj[k]}" for k in ('title', 'watch_id', 'action', 'status', 'error') if rj.get(k))
    if name == 'cancel_scheduled_task':
        parts = []
        if rj.get('task_id'):
            parts.append(f"task_id: {rj.get('task_id')}")
        if rj.get('error'):
            parts.append(f"error: {rj.get('error')}")
        return "; ".join(parts) if parts else "cancelled"
    if name == 'edit_scheduled_task':
        parts = []
        if rj.get('title'):
            parts.append(f"title: {rj.get('title')}")
        if rj.get('task_id'):
            parts.append(f"task_id: {rj.get('task_id')}")
        if rj.get('cron_schedule'):
            parts.append(f"cron: {rj.get('cron_schedule')}")
        if rj.get('is_active') is not None:
            parts.append(f"active: {rj.get('is_active')}")
        if rj.get('error'):
            parts.append(f"error: {rj.get('error')}")
        return "; ".join(parts) if parts else "edited"
    return ""


def _digest_artifact_settings_tool(tool_execution) -> str:
    """One-line digest for artifact_settings so later turns know the artifact's
    link, who can open it and its schedule without calling it again."""
    if tool_execution.tool_name != 'artifact_settings':
        return ""
    rj = tool_execution.result_json or {}
    parts = []
    if rj.get('artifact_id'):
        parts.append(f"artifact_id: {rj.get('artifact_id')}")
    if rj.get('changed'):
        parts.append("changed: " + ", ".join(str(c) for c in rj.get('changed')[:6]))
    if rj.get('url'):
        parts.append(f"url: {rj.get('url')}")
    if rj.get('visibility'):
        parts.append(f"visibility: {rj.get('visibility')}")
    if rj.get('shared_with'):
        parts.append("shared with: " + ", ".join(str(e) for e in rj.get('shared_with')[:10]))
    if rj.get('notified'):
        parts.append("emailed link to: " + ", ".join(str(e) for e in rj.get('notified')[:10]))
    if rj.get('publish_status') and rj.get('publish_status') != 'ready':
        parts.append(f"publish: {rj.get('publish_status')}")
    if rj.get('cron_schedule'):
        parts.append(f"cron: {rj.get('cron_schedule')}" + (" (emails user)" if rj.get('notify_me') else ""))
    if rj.get('error'):
        parts.append(f"error: {rj.get('error')}")
    return "; ".join(parts)


# File/mail connector tools whose cross-turn digest we hand-build. The mail
# tools (list_emails / search_email / read_email, added for Outlook mailboxes)
# are thin subclasses of the file tools and return the IDENTICAL result shape,
# so they digest through the exact same code — just add the names here.
_FILE_LIST_TOOLS = ('list_files', 'search_files', 'list_emails', 'search_email',
                    'list_chat_messages', 'search_chat_messages')
_FILE_READ_TOOLS = ('read_file', 'read_email', 'read_note', 'read_chat_thread')
_FILE_DIGEST_TOOLS = _FILE_LIST_TOOLS + _FILE_READ_TOOLS + ('attach_file',)

# Rows of a listing to keep in the cross-turn digest, each WITH its id. The id
# is what lets a follow-up turn ("read email 1", "open that file") address the
# item directly via read_email/read_file instead of re-listing to rediscover it.
_LIST_PREVIEW_ROWS = 8
# Cross-turn excerpt budget for a read's text/CSV body. The old 200 chars was
# too little — the model lost the content between turns and re-read the same
# file/email. Only the last _RECENT_FULL messages render this in full
# (MessagesSection minifies older ones), so the bigger budget is paid a bounded
# number of times, never once per historical read.
_READ_SNIPPET_MAX_CHARS = 1200


def _digest_file_tool(tool_execution, allow_llm_see_data: bool = True) -> str:
    """Digest for the file/mail connector tools (list_files / search_files /
    read_file / attach_file and their mail aliases list_emails / search_email /
    read_email).

    Without this, these fall through to the generic 60-char result_summary, so a
    later turn loses the file/email listing (and re-lists) and loses a read
    item's content (and re-reads). We keep identifiers + a bounded preview —
    never the full payload, and never any base64. Returns "" for other tools so
    callers fall through. The read text snippet is gated on allow_llm_see_data.
    """
    name = getattr(tool_execution, 'tool_name', None)
    if name not in _FILE_DIGEST_TOOLS:
        return ""
    rj = getattr(tool_execution, 'result_json', None) or {}
    if not isinstance(rj, dict):
        return ""

    if name in _FILE_LIST_TOOLS:
        files = rj.get('files') or []
        total = rj.get('file_count')
        if not isinstance(total, int):
            total = len(files)
        shown = []
        for f in files[:_LIST_PREVIEW_ROWS]:
            if not isinstance(f, dict):
                continue
            nm = str(f.get('name') or f.get('id') or '?')[:60]
            fid = f.get('id')
            shown.append(f"{nm} [id={fid}]" if fid else nm)
        parts = []
        q = rj.get('query')
        if q:
            parts.append(f'q="{str(q)[:60]}"')
        head = f"found {total}"
        if shown:
            more = f" (+{total - len(shown)} more)" if total > len(shown) else ""
            head += " — [" + "; ".join(shown) + f"]{more}"
        parts.append(head)
        if rj.get('truncated') or rj.get('capped'):
            parts.append("truncated")
        return "; ".join(parts)

    if name in _FILE_READ_TOOLS:
        parts = []
        fid = rj.get('file_id')
        if fid:
            parts.append(f"file: {str(fid)[:80]}")
        ct = rj.get('content_type')
        if ct:
            parts.append(ct)
        if ct == 'tabular':
            rc, cc = rj.get('row_count'), rj.get('col_count')
            if rc is not None and cc is not None:
                parts.append(f"{rc}×{cc}")
        elif ct == 'images':
            n = rj.get('image_count') or len(rj.get('image_file_ids') or [])
            tot = rj.get('pages_total')
            parts.append(f"{n} of {tot} page image(s)" if tot else f"{n} page image(s)")
            ids = rj.get('image_file_ids') or []
            if ids:
                parts.append("img_ids: " + ", ".join(str(i) for i in ids[:4]))
        elif ct in ('text', 'json'):
            txt = rj.get('text') or rj.get('csv') or ''
            parts.append(f"{len(txt)} chars")
            if txt and allow_llm_see_data:
                snippet = txt[:_READ_SNIPPET_MAX_CHARS].replace('\n', ' ')
                parts.append(
                    f'"{snippet}…"' if len(txt) > _READ_SNIPPET_MAX_CHARS else f'"{snippet}"'
                )
        if rj.get('windowed'):
            parts.append(f"window {rj.get('byte_count')}B of {rj.get('total_size')}"
                         + (" eof" if rj.get('eof') else ""))
        if rj.get('pages_shown'):
            parts.append(f"pages {rj.get('pages_shown')} of {rj.get('pages_total')}")
        if ct == 'images':
            # The pixels were seen in that turn and are gone from context now —
            # this line is the durable memory that seeing happened, and how to
            # look again.
            parts.append("viewed by vision — re-view with read_file")
        sfid = rj.get('session_file_id')
        if sfid:
            parts.append(f"session_file_id: {sfid}")
        if rj.get('truncated'):
            parts.append("truncated")
        return "; ".join(parts)

    if name == 'attach_file':
        parts = []
        n = rj.get('attached_count')
        if isinstance(n, int):
            parts.append(f"attached {n}")
        files = rj.get('files') or rj.get('attached') or []
        names = [str(f.get('file_name') or f.get('filename') or f.get('id'))
                 for f in files[:5] if isinstance(f, dict)]
        if names:
            parts.append(", ".join(names))
        if rj.get('error'):
            parts.append(f"error: {str(rj.get('error'))[:80]}")
        return "; ".join(parts) if parts else "attached"

    return ""


def _digest_notification_tool(tool_execution) -> str:
    """One-line digest for notification tools (send_email today; Slack/Teams
    later) so the conversation history records that the user was notified, with
    recipient + subject. Returns an empty string for other tools so callers can
    fall through to the next elif.
    """
    name = tool_execution.tool_name
    rj = tool_execution.result_json or {}
    if name == 'send_email':
        parts = []
        if rj.get('recipient'):
            parts.append(f"to: {rj.get('recipient')}")
        if rj.get('subject'):
            subj = str(rj.get('subject'))
            parts.append(f"subject: {subj[:80]}{'…' if len(subj) > 80 else ''}")
        atts = rj.get('attachments') or []
        if atts:
            sent = [a for a in atts if a.get('success')]
            failed = [a for a in atts if not a.get('success')]
            names = ", ".join((a.get('filename') or a.get('ref_id') or '?') for a in sent[:5])
            if names:
                parts.append(f"attached: {names}")
            if failed:
                parts.append(f"attach_failed: {len(failed)}")
        if rj.get('error'):
            parts.append(f"error: {rj.get('error')}")
        return "; ".join(parts)
    if name == 'notify':
        parts = []
        results = rj.get('results') or []
        reached = [r for r in results if r.get('delivered')]
        if reached:
            who = ", ".join(r.get('email', '?') for r in reached[:5])
            parts.append(f"notified: {who}")
        if rj.get('subject'):
            subj = str(rj.get('subject'))
            parts.append(f"subject: {subj[:80]}{'…' if len(subj) > 80 else ''}")
        if rj.get('rejected'):
            parts.append(f"skipped_non_members: {', '.join(rj.get('rejected'))}")
        if rj.get('error'):
            parts.append(f"error: {rj.get('error')}")
        return "; ".join(parts) if parts else "notified"
    if name == 'react_to_message':
        if rj.get('success'):
            return f"reacted {rj.get('emoji')} to the user's message"
        return f"error: {rj.get('error')}"
    return ""


class MessageContextBuilder:
    """
    Builds conversation message context for agent execution.
    
    Ports the proven logic from agent._build_messages_context() with
    completion history, widget associations, and step information.
    """
    
    def __init__(self, db: AsyncSession, organization, report, user=None):
        self.db = db
        self.report = report
        self.organization = organization
        # Who reads this history (None: the report's owner).
        self.user = user
        self.organization_settings = organization.settings if organization else None
        # ContextHub keeps one builder for the lifetime of an agent run. Tool
        # executions are immutable once terminal, so retain their already-
        # bounded history projections across the planner's repeated context
        # refreshes. This matters for old read_query rows whose full JSON can
        # take PostgreSQL seconds to parse even when SQL returns only a digest.
        self._terminal_tool_context_cache: Dict[str, Any] = {}
        # (execution id, max rows) -> the artifact_chat history rows of a
        # terminal create_data call; see _with_history_rows.
        self._history_rows_cache: Dict[tuple, list] = {}
        # Populated from the same batched block/tool query used to render the
        # conversation. AgentV2 adopts it once at run start, so durable replay
        # adds no query to the critical path.
        from app.ai.context.transcript import Transcript
        self._durable_transcript = Transcript()
        self._durable_tool_execution_ids: set[str] = set()
        # AgentV2 opts in before its initial warm-context build. Other callers
        # keep the long-standing rendered Tool: lines and pay no transcript
        # assembly cost.
        self.use_durable_transcript = False
        # Completions whose tool turns must NOT be rebuilt into the durable
        # transcript — the agent's own in-progress completion when it reloads
        # history mid-run: its calls already live in the run's transcript, and
        # replaying them twice duplicates provider call ids.
        self.durable_exclude_completion_ids: set = set()
        # The completion this run is writing. With the durable transcript its
        # calls arrive natively, in order; its earlier reasoning rendered here
        # would land after their results as a stale plan to repeat them.
        self.live_completion_id: Optional[str] = None
        # Scheduled runs replay earlier runs' tool results as digests (summary
        # + ids) instead of full payloads; see build_durable_transcript.
        self.durable_digest_prior_results = False
        # (type, id) of a mentioned object -> whether this reader may open it.
        # The history is rebuilt on every planner iteration; one check per run.
        self._mention_usable: Dict[tuple, bool] = {}

    async def _usable_mentions(self, mentions) -> set:
        """The ``(type, id)`` pairs of mentioned objects this reader may open
        (app.services.mention_access). Empty when that cannot be told."""
        from app.services.mention_access import mention_key, mention_reader, usable_mention_ids
        wanted = {mention_key(m) for m in mentions if m.object_id}
        new = wanted - set(self._mention_usable)
        if new:
            try:
                reader = await mention_reader(self.db, None, self.report, self.user)
                usable = await usable_mention_ids(self.db, self.organization, reader, new)
            except Exception:
                logger.warning("mentions in the history could not be checked", exc_info=True)
                return set()
            self._mention_usable.update({key: key in usable for key in new})
        return {key for key in wanted if self._mention_usable.get(key)}

    def get_durable_transcript(self):
        """Return the native tool turns from the latest live-window build."""
        return self._durable_transcript

    async def _protected_head_completions(self):
        """The report's opening exchange (never folded into the compaction
        summary). Rendered ahead of the summary once
        a watermark exists, so 'what was my first ask' stays answerable.
        After /clear, only the opening exchange of the fresh context: nothing
        at or before the newest clear boundary may reach the agent."""
        try:
            from app.services.context_compaction_service import (
                PROTECT_FIRST_N, COMPACTION_MESSAGE_TYPE, ContextCompactionService,
            )
            cleared_at = await ContextCompactionService.clear_boundary_created_at(
                self.db, str(self.report.id)
            )
            query = (
                select(Completion)
                .options(lazyload("*"))
                .filter(Completion.report_id == self.report.id)
                .filter(Completion.deleted_at.is_(None))
                .filter(Completion.message_type != COMPACTION_MESSAGE_TYPE)
                .filter((Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent"))
                .order_by(Completion.created_at.asc())
                .limit(PROTECT_FIRST_N)
            )
            if cleared_at is not None:
                query = query.filter(Completion.created_at > cleared_at)
            rows = (await self.db.execute(query)).scalars().all()
            return list(rows)
        except Exception:
            return []

    @staticmethod
    def _plain_text_of(completion) -> str:
        """Prompt/completion content without tool digests — enough for the
        protected opening exchange, which only needs verbatim recall."""
        try:
            if completion.role == 'user':
                src = completion.prompt
            else:
                src = completion.completion
            if isinstance(src, dict):
                return (src.get('content') or '').strip()
            return str(src or '').strip()
        except Exception:
            return ''

    async def _compaction_state(self):
        """Load the report's rolling-compaction state.

        Returns (summary_text, watermark_created_at); (None, None) when the
        report has never been compacted. Fail-open: any error renders the
        full window exactly as before compaction existed."""
        try:
            from app.services.context_compaction_service import (
                ContextCompactionService, render_summary_for_prompt,
            )
            if not self.report:
                return None, None
            state = await ContextCompactionService.get_state(self.db, str(self.report.id))
            if not state:
                return None, None
            watermark_created_at = None
            if state.covers_until_completion_id:
                watermark_created_at = (await self.db.execute(
                    select(Completion.created_at)
                    .where(Completion.id == state.covers_until_completion_id)
                )).scalar_one_or_none()
            summary_text = render_summary_for_prompt(state.summary_json or {})
            return (summary_text or None), watermark_created_at
        except Exception:
            return None, None

    async def _attachments_by_completion(self, completion_ids):
        """Files uploaded WITH each user message, for temporal grounding in
        history — 'the screenshot I sent earlier' is unresolvable unless the
        turn that carried it says so. One batched query; names + ids only
        (the <files> index owns previews)."""
        if not completion_ids:
            return {}
        try:
            # Upload links and Rerun links (prompt.file_ids) alike.
            from app.services.completion_attachments import attached_files_by_completion
            attached = await attached_files_by_completion(self.db, list(completion_ids))
            return {
                cid: [
                    f"{getattr(f, 'filename', '?')} ({getattr(f, 'content_type', None) or 'file'}, id={f.id})"
                    for f in files
                ]
                for cid, files in attached.items()
            }
        except Exception:
            return {}

    async def _load_window_events(self, since_ts):
        """Silent session events (role='event') within the rendered window.

        Fetched by time-range — NOT through the max_messages window query — so a
        burst of events can never push real turns out of the detailed window.
        Only LLM-visible kinds are returned; pure-audit kinds are dropped."""
        if since_ts is None:
            return []
        try:
            rows = (await self.db.execute(
                select(Completion)
                .options(lazyload("*"))
                .filter(Completion.report_id == self.report.id)
                .filter(Completion.role == EVENT_ROLE)
                .filter(Completion.created_at >= since_ts)
                .order_by(Completion.created_at.asc())
            )).scalars().all()
        except Exception:
            return []
        return [r for r in rows if is_event_kind_llm_visible(getattr(r, 'message_type', '') or '')]

    @staticmethod
    def _event_text(completion) -> str:
        """The one-line ledger text for a session event (from prompt.content)."""
        try:
            p = completion.prompt or {}
            if isinstance(p, dict):
                return str(p.get('content') or p.get('summary') or '').strip()
            return str(p or '').strip()
        except Exception:
            return ''

    @staticmethod
    def _collapse_event_runs(entries):
        """Collapse consecutive same-kind events, carrying a ×N count.

        `entries` is a list of dicts each with at least `is_event` and `kind`.
        Adjacency (after the chronological sort) with no conversational turn
        between is what a 'run' means — e.g. three model toggles in a row become
        one line with count=3. The LATEST entry of a run is kept (so the newest
        value, e.g. the current model, wins); callers append the '(×N)' suffix
        to their own text field. Text-agnostic so both the string and object
        builders can reuse it."""
        out = []
        for e in entries:
            if (
                e.get('is_event')
                and out
                and out[-1].get('is_event')
                and out[-1].get('kind') == e.get('kind')
            ):
                cnt = out[-1].get('count', 1) + 1
                e = dict(e)
                e['count'] = cnt
                out[-1] = e  # keep the latest entry of the run
                continue
            out.append(dict(e))
        return out

    async def _load_tool_execution_for_context(self, tool_execution_id: str):
        """Load one execution through the same bounded batch path as build()."""
        loaded = await self._load_tool_executions_for_context([str(tool_execution_id)])
        return loaded.get(str(tool_execution_id))

    def _history_max_rows(self, allow_llm_see_data: bool) -> int:
        if allow_llm_see_data and getattr(self.report, "report_type", None) == "artifact_chat":
            return HISTORY_RESULT_ROWS_ARTIFACT_CHAT
        return 1

    async def _with_history_rows(
        self, tool_exec_by_id: Dict[str, Any], max_rows: int
    ) -> Dict[str, Any]:
        """Give create_data history its earlier rows on artifact_chat threads.

        The stored context summary keeps one create_data row. When
        ``max_rows`` > 1, read the bounded ``data_preview`` rows from the
        result and return copies of those executions whose summary and
        result carry them. The loaded executions — the reuse cache and
        everything persisted — are never modified.
        """
        if max_rows <= 1:
            return tool_exec_by_id
        ids = [
            execution_id
            for execution_id, execution in tool_exec_by_id.items()
            if getattr(execution, "tool_name", None) == "create_data"
            and getattr(execution, "status", None) == "success"
        ]
        if not ids:
            return tool_exec_by_id
        rows_by_id = {
            execution_id: self._history_rows_cache[(execution_id, max_rows)]
            for execution_id in ids
            if (execution_id, max_rows) in self._history_rows_cache
        }
        missing = [execution_id for execution_id in ids if execution_id not in rows_by_id]
        if missing:
            try:
                projections = await self._load_create_data_result_projections(missing)
            except Exception:
                projections = None
            for execution_id in missing if projections is not None else ():
                try:
                    rows = _preview_history_rows(projections.get(execution_id), max_rows)
                except Exception:
                    rows = []
                rows_by_id[execution_id] = rows
                # Terminal executions never change, so their rows are read
                # once per builder (the planner rebuilds history several
                # times per loop iteration).
                if tool_exec_by_id[execution_id].status in TERMINAL_TOOL_EXECUTION_STATUSES:
                    self._history_rows_cache[(execution_id, max_rows)] = rows
        enriched = dict(tool_exec_by_id)
        for execution_id, rows in rows_by_id.items():
            if len(rows) <= 1:
                continue
            execution = tool_exec_by_id[execution_id]
            try:
                summary = tool_context_for_replay(execution.context_summary_json)
                if not isinstance(summary, dict):
                    summary = build_tool_context_summary(
                        "create_data", execution.result_json
                    )
                if not isinstance(summary, dict):
                    continue
                preview = summary.get("data_preview")
                body = dict(summary)
                body["data_preview"] = {
                    **(preview if isinstance(preview, dict) else {}),
                    "rows": list(rows),
                }
                enriched[execution_id] = SimpleNamespace(
                    **{**vars(execution), "context_summary_json": body, "result_json": body}
                )
            except Exception:
                # Malformed history data keeps today's history, never fails it.
                continue
        return enriched

    async def _load_tool_executions_for_context(
        self,
        tool_execution_ids: List[str],
        completion_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Batch-load history metadata while projecting row-heavy results.

        ToolExecution.result_json is intentionally retained in full for the UI
        and audit trail. Conversation history needs only a digest. In
        particular, create_data stores ``data`` and read_query stores complete
        datasets in ``results[*].data``; selecting the ORM entity decoded those
        multi-megabyte payloads on every planner refresh.
        """
        ids = list(dict.fromkeys(str(value) for value in tool_execution_ids if value))
        completion_ids = list(
            dict.fromkeys(str(value) for value in (completion_ids or []) if value)
        )
        if not ids and not completion_ids:
            return {}

        loaded: Dict[str, Any] = {
            execution_id: self._terminal_tool_context_cache[execution_id]
            for execution_id in ids
            if execution_id in self._terminal_tool_context_cache
        }
        if completion_ids:
            loaded.update(
                {
                    execution_id: execution
                    for execution_id, execution in self._terminal_tool_context_cache.items()
                    if str(getattr(execution, "completion_id", "") or "")
                    in completion_ids
                }
            )
        missing_ids = [execution_id for execution_id in ids if execution_id not in loaded]
        if not missing_ids and not completion_ids:
            return loaded

        predicates = []
        # The native replay path asks for every execution belonging to the
        # visible completions so it can recover an intent even when SIGKILL
        # happened before a CompletionBlock was written. That predicate is a
        # superset of the block ids; adding ``id IN (...) OR completion IN``
        # made SQLite/PostgreSQL choose a worse plan for no extra coverage.
        if missing_ids and not completion_ids:
            predicates.append(ToolExecution.id.in_(missing_ids))
        if completion_ids:
            completion_predicate = AgentExecution.completion_id.in_(completion_ids)
            if loaded:
                completion_predicate = and_(
                    completion_predicate,
                    ToolExecution.id.not_in(list(loaded)),
                )
            predicates.append(completion_predicate)
        if not predicates:
            return loaded

        tool_query = select(
            ToolExecution.id,
            ToolExecution.tool_name,
            ToolExecution.tool_action,
            ToolExecution.kind,
            ToolExecution.arguments_json,
            ToolExecution.agent_execution_id,
            ToolExecution.plan_decision_id,
            ToolExecution.provider_call_id,
            ToolExecution.provider_name,
            ToolExecution.provider_signature,
            ToolExecution.action_index,
            ToolExecution.status,
            ToolExecution.result_summary,
            ToolExecution.context_summary_json,
            ToolExecution.created_widget_id,
            ToolExecution.created_step_id,
            ToolExecution.error_message,
            ToolExecution.updated_at,
            # Tool time in context (docs/design/background-tool-execution.md §5).
            ToolExecution.started_at,
            ToolExecution.completed_at,
            ToolExecution.duration_ms,
            ToolExecution.background_at,
            ToolExecution.progress_json,
        )
        if completion_ids:
            tool_query = tool_query.add_columns(
                AgentExecution.completion_id,
            ).join(
                AgentExecution,
                AgentExecution.id == ToolExecution.agent_execution_id,
            )
        else:
            # Preserve the legacy lookup's original no-join query plan.
            tool_query = tool_query.add_columns(
                null().label("completion_id"),
            )
        rows = await self.db.execute(tool_query.where(or_(*predicates)))
        newly_loaded_ids: list[str] = []
        for row in rows:
            newly_loaded_ids.append(str(row.id))
            context_summary = _json_value(row.context_summary_json)
            loaded[str(row.id)] = SimpleNamespace(
                id=row.id,
                tool_name=row.tool_name,
                tool_action=row.tool_action,
                # Decision steps are not tool calls: build_durable_transcript
                # leaves them out by it.
                kind=row.kind,
                arguments_json=_json_value(row.arguments_json) or {},
                agent_execution_id=row.agent_execution_id,
                plan_decision_id=row.plan_decision_id,
                provider_call_id=row.provider_call_id,
                provider_name=row.provider_name,
                provider_signature=row.provider_signature,
                action_index=row.action_index,
                status=row.status,
                result_summary=row.result_summary,
                context_summary_json=context_summary,
                created_widget_id=row.created_widget_id,
                created_step_id=row.created_step_id,
                error_message=row.error_message,
                updated_at=row.updated_at,
                started_at=row.started_at,
                completed_at=row.completed_at,
                duration_ms=row.duration_ms,
                background_at=row.background_at,
                progress_json=_json_value(row.progress_json),
                completion_id=row.completion_id,
                # New executions carry the exact bounded history projection in
                # a separate small column. Historical rows use the behavior-
                # preserving JSON projection once, then write it through.
                result_json=tool_context_for_replay(context_summary),
            )

        read_query_ids = [
            execution_id for execution_id in newly_loaded_ids
            if (
                loaded[execution_id].tool_name == "read_query"
                and not isinstance(loaded[execution_id].context_summary_json, dict)
            )
        ]
        create_data_ids = [
            execution_id for execution_id in newly_loaded_ids
            if (
                loaded[execution_id].tool_name == "create_data"
                and not isinstance(loaded[execution_id].context_summary_json, dict)
            )
        ]
        summarized_ids = {
            execution_id
            for execution_id in newly_loaded_ids
            if isinstance(loaded[execution_id].context_summary_json, dict)
        }
        projected_ids = set(read_query_ids) | set(create_data_ids) | summarized_ids
        regular_ids = [
            execution_id for execution_id in newly_loaded_ids
            if execution_id not in projected_ids
        ]

        if regular_ids:
            result_rows = await self.db.execute(
                select(ToolExecution.id, ToolExecution.result_json)
                .where(ToolExecution.id.in_(regular_ids))
            )
            for row in result_rows:
                loaded[str(row.id)].result_json = _json_value(row.result_json)

        if create_data_ids:
            projections = await self._load_create_data_result_projections(create_data_ids)
            for execution_id in create_data_ids:
                loaded[execution_id].result_json = projections.get(execution_id, {})
        else:
            projections = {}
        persistable_ids = set(projections)

        if read_query_ids:
            projections = await self._load_read_query_result_projections(read_query_ids)
            for execution_id in read_query_ids:
                loaded[execution_id].result_json = projections.get(execution_id, {})
            persistable_ids.update(projections)

        await persist_tool_context_projections(
            self.db,
            [
                {
                    "id": execution_id,
                    "tool_name": loaded[execution_id].tool_name,
                    "status": loaded[execution_id].status,
                    "updated_at": loaded[execution_id].updated_at,
                    "result_json": loaded[execution_id].result_json,
                }
                for execution_id in persistable_ids
            ],
        )

        for execution_id in newly_loaded_ids:
            execution = loaded.get(execution_id)
            if (
                execution is not None
                and execution.status in TERMINAL_TOOL_EXECUTION_STATUSES
            ):
                self._terminal_tool_context_cache[execution_id] = execution

        if completion_ids:
            return {
                execution_id: execution
                for execution_id, execution in loaded.items()
                if (
                    execution_id in ids
                    or str(getattr(execution, "completion_id", "") or "")
                    in completion_ids
                )
            }
        return {execution_id: loaded[execution_id] for execution_id in ids if execution_id in loaded}

    async def _load_decrypted_results(
        self, tool_execution_ids: List[str]
    ) -> List[tuple]:
        """Hydrate result_json for rows SQL could not project (encrypted ones).

        Returns (id, result_json) pairs. Reading through the ORM column type is
        what decrypts; the caller then projects in Python. Only ever called for
        rows whose envelope marker was detected, so the common all-plaintext
        path never issues this query.
        """
        if not tool_execution_ids:
            return []
        rows = await self.db.execute(
            select(ToolExecution.id, ToolExecution.result_json)
            .where(ToolExecution.id.in_(tool_execution_ids))
        )
        return [(str(row.id), _json_value(row.result_json)) for row in rows]

    async def _load_create_data_result_projection(self, tool_execution_id: str) -> Dict[str, Any]:
        projections = await self._load_create_data_result_projections([str(tool_execution_id)])
        return projections.get(str(tool_execution_id), {})

    async def _load_create_data_result_projections(
        self, tool_execution_ids: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        fields = (
            "success", "data_preview", "stats", "data_model", "view",
            "created_visualization_ids", "query_id", "query_timings",
            "codegen_ms", "execution_ms", "errors",
        )
        if _is_postgres_session(self.db):
            projected_columns = ",\n".join(
                f"result_json->'{field}' AS \"{field}\"" for field in fields
            )
            data_shape_columns = """
                result_json->'data'->'columns' AS data_columns,
                result_json->'data'->'rows'->0 AS data_first_row,
                CASE
                    WHEN json_typeof(result_json->'data'->'rows') = 'array'
                    THEN json_array_length(result_json->'data'->'rows')
                    ELSE NULL
                END AS data_row_count
            """
        else:
            projected_columns = ",\n".join(
                f"json_extract(result_json, '$.{field}') AS \"{field}\"" for field in fields
            )
            data_shape_columns = """
                json_extract(result_json, '$.data.columns') AS data_columns,
                json_extract(result_json, '$.data.rows[0]') AS data_first_row,
                json_array_length(result_json, '$.data.rows') AS data_row_count
            """
        # Encrypted results are opaque to the JSON operators above. Flag them per
        # row and hydrate just those through the ORM, which decrypts.
        encrypted_sql = envelope_marker_sql(
            "result_json", postgres=_is_postgres_session(self.db)
        )
        stmt = text(
            f"""
            SELECT id, {projected_columns}, {data_shape_columns},
                   {encrypted_sql} AS encrypted_marker
            FROM tool_executions
            WHERE id IN :tool_execution_ids
            """
        ).bindparams(bindparam("tool_execution_ids", expanding=True))
        rows = await self.db.execute(stmt, {"tool_execution_ids": tool_execution_ids})
        projections: Dict[str, Dict[str, Any]] = {}
        encrypted_ids: List[str] = []
        for row in rows:
            if row.encrypted_marker is not None:
                encrypted_ids.append(str(row.id))
                continue
            projection = {
                field: _json_value(getattr(row, field))
                for field in fields
                if getattr(row, field) is not None
            }
            # Some older create_data rows predate self-describing previews.
            # Derive their shape in SQL without selecting the complete rows
            # array, then normalize it into the existing preview contract.
            preview = projection.get("data_preview")
            if not isinstance(preview, dict):
                preview = {}
            data_columns = _json_value(row.data_columns)
            if not preview.get("columns") and isinstance(data_columns, list):
                preview["columns"] = data_columns
            data_first_row = _json_value(row.data_first_row)
            if (
                not preview.get("rows")
                and not preview.get("data_hidden")
                and data_first_row is not None
            ):
                # Preserve the historical digest contract: before previews
                # were stored, create_data history showed the first result
                # row. Project exactly that row rather than hydrating the full
                # dataset.
                preview["rows"] = [data_first_row]
            if preview.get("row_count") is None and row.data_row_count is not None:
                preview["row_count"] = row.data_row_count
            if preview:
                projection["data_preview"] = preview
            projections[str(row.id)] = projection
        for execution_id, result in await self._load_decrypted_results(encrypted_ids):
            projections[execution_id] = _project_create_data_result(result)
        return projections

    async def _load_read_query_result_projections(
        self, tool_execution_ids: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """Project nested read_query metadata without selecting results[*].data."""
        encrypted_sql = envelope_marker_sql(
            "te.result_json", postgres=_is_postgres_session(self.db)
        )
        if _is_postgres_session(self.db):
            statement = f"""
                SELECT
                    te.id,
                    te.result_json->'success' AS success,
                    COALESCE(expanded.item->>'query_id', te.result_json->>'query_id') AS query_id,
                    COALESCE(expanded.item->>'visualization_id', te.result_json->>'visualization_id') AS visualization_id,
                    COALESCE(expanded.item->>'title', te.result_json->>'title') AS title,
                    COALESCE(expanded.item->'data_preview', te.result_json->'data_preview') AS data_preview,
                    COALESCE(expanded.item->>'error', te.result_json->>'error') AS error,
                    te.result_json->'errors' AS errors,
                    {encrypted_sql} AS encrypted_marker
                FROM tool_executions AS te
                LEFT JOIN LATERAL json_array_elements(
                    CASE
                        WHEN json_typeof(te.result_json->'results') = 'array'
                        THEN te.result_json->'results'
                        ELSE '[]'::json
                    END
                ) WITH ORDINALITY AS expanded(item, item_index) ON TRUE
                WHERE te.id IN :tool_execution_ids
                ORDER BY te.id, expanded.item_index
            """
        else:
            statement = f"""
                SELECT
                    te.id,
                    json_extract(te.result_json, '$.success') AS success,
                    COALESCE(json_extract(item.value, '$.query_id'), json_extract(te.result_json, '$.query_id')) AS query_id,
                    COALESCE(json_extract(item.value, '$.visualization_id'), json_extract(te.result_json, '$.visualization_id')) AS visualization_id,
                    COALESCE(json_extract(item.value, '$.title'), json_extract(te.result_json, '$.title')) AS title,
                    COALESCE(json_extract(item.value, '$.data_preview'), json_extract(te.result_json, '$.data_preview')) AS data_preview,
                    COALESCE(json_extract(item.value, '$.error'), json_extract(te.result_json, '$.error')) AS error,
                    json_extract(te.result_json, '$.errors') AS errors,
                    {encrypted_sql} AS encrypted_marker
                FROM tool_executions AS te
                LEFT JOIN json_each(te.result_json, '$.results') AS item ON 1 = 1
                WHERE te.id IN :tool_execution_ids
                ORDER BY te.id, CAST(item.key AS INTEGER)
            """
        stmt = text(statement).bindparams(bindparam("tool_execution_ids", expanding=True))
        rows = await self.db.execute(stmt, {"tool_execution_ids": tool_execution_ids})
        projected: Dict[str, Dict[str, Any]] = {}
        encrypted_ids: List[str] = []
        for row in rows:
            execution_id = str(row.id)
            if row.encrypted_marker is not None:
                if execution_id not in encrypted_ids:
                    encrypted_ids.append(execution_id)
                continue
            result = projected.setdefault(
                execution_id,
                {
                    "success": _json_value(row.success),
                    "results": [],
                    "errors": _json_value(row.errors),
                },
            )
            item = {
                "query_id": row.query_id,
                "visualization_id": row.visualization_id,
                "title": row.title,
                "data_preview": _json_value(row.data_preview),
                "error": row.error,
            }
            if any(value is not None for value in item.values()):
                result["results"].append(item)
        for execution_id, result_json in await self._load_decrypted_results(encrypted_ids):
            projected[execution_id] = _project_read_query_result(result_json)
        return projected
    
    async def build_context(
        self,
        max_messages: int = 20,
        role_filter: Optional[List[str]] = None
    ) -> str:
        """
        Build clean conversation context showing user prompts and system responses.
        
        Format:
        - User messages: show prompt content
        - System messages: show reasoning + assistant messages from completion blocks
        
        Args:
            max_messages: Maximum number of message pairs to include
            role_filter: Filter by specific roles (e.g., ['user', 'system'])
        
        Returns:
            Formatted conversation context string
        """
        from app.models.completion_block import CompletionBlock
        
        if getattr(self.organization, "withhold_unverified_company_content", False) is True:
            return ""
        conversation = []
                   # Check organization settings for data visibility
        allow_llm_see_data = True
        if self.organization_settings:
            try:
                # Get the config dictionary from the organization settings
                settings_dict = self.organization_settings.config
                allow_llm_see_data = settings_dict.get("allow_llm_see_data", {}).get("value", True)
            except:
                allow_llm_see_data = False  # Default to True if settings unavailable
        history_max_rows = self._history_max_rows(allow_llm_see_data)
                    
        # Fetch only the most recent window instead of ALL completions then
        # slicing [-max_messages:] in Python (was O(conversation length) every
        # iteration). +1 covers dropping a trailing in-progress user completion.
        # Queued prompts are not part of the conversation yet — they run later.
        summary_text, watermark_created_at = await self._compaction_state()
        completions_query = _not_sub_agent_child(
            select(Completion)
            .options(lazyload("*"))
            .filter(Completion.report_id == self.report.id)
            .filter(Completion.message_type != 'context_compaction')
            .filter(Completion.status != 'queued')
            # Silent session events don't consume the turn budget — they're
            # merged back in by timestamp below so a burst can't push out turns.
            .filter(Completion.role != EVENT_ROLE)
            .order_by(Completion.created_at.desc())
            .limit(max_messages + 1)
        )
        if watermark_created_at is not None:
            completions_query = completions_query.filter(Completion.created_at > watermark_created_at)
        report_completions = (await self.db.execute(completions_query)).scalars().all()
        report_completions = list(reversed(report_completions))  # restore chronological order

        # Skip the last completion if it's from a user (current incomplete conversation)
        completions_to_process = (
            report_completions[:-1] 
            if report_completions and report_completions[-1].role == 'user' 
            else report_completions
        )
        
        # Apply role filter if provided
        if role_filter:
            completions_to_process = [
                c for c in completions_to_process 
                if c.role in role_filter
            ]
        
        # Limit to max_messages (considering pairs)
        completions_to_process = completions_to_process[-max_messages:]

        # Steering rows targeting a STILL-RUNNING completion reach the planner
        # via <steering_updates> — including them here too would duplicate
        # them as unanswered asks. Finished-run steers stay (labeled below).
        in_progress_system_ids = {
            str(c.id) for c in report_completions
            if c.role == 'system' and c.status == 'in_progress'
        }
        completions_to_process = [
            c for c in completions_to_process
            if not (
                c.role == 'user'
                and getattr(c, 'message_type', None) == 'steering'
                and str(getattr(c, 'parent_id', None)) in in_progress_system_ids
            )
        ]

        attachments_map = await self._attachments_by_completion(
            [str(c.id) for c in completions_to_process if c.role == 'user']
        )

        for completion in completions_to_process:
            timestamp = completion.created_at.strftime("%H:%M")

            if completion.role == 'user':
                # User message: show prompt content
                content = completion.prompt.get('content', '') if completion.prompt else ''
                if content.strip():
                    # Steering rows chronologically FOLLOW the assistant answer
                    # that already incorporated them — label them so they don't
                    # read as new, unanswered requests.
                    if getattr(completion, 'message_type', None) == 'steering':
                        line = f"User ({timestamp}, steered mid-run — already handled in the assistant turn above): {content.strip()}"
                    else:
                        line = f"User ({timestamp}): {content.strip()}"
                    atts = attachments_map.get(str(completion.id))
                    if atts:
                        line += "\n[attached: " + "; ".join(atts) + "]"
                    conversation.append({
                        'sort_ts': completion.created_at, 'is_event': False,
                        'kind': None, 'text': line,
                    })

            elif completion.role == 'system':
                # System message: get reasoning + assistant from completion blocks + tool executions
                blocks_result = await self.db.execute(
                    select(CompletionBlock)
                    .filter(CompletionBlock.completion_id == completion.id)
                    .order_by(CompletionBlock.block_index.asc())
                )
                blocks = blocks_result.scalars().all()
                decision_reasoning = await _planner_reasoning_by_decision(self.db, blocks)
                seen_decisions: set = set()

                system_parts = []
                in_knowledge_wrap = False

                # Collect reasoning, assistant messages, and tool executions from blocks
                for block in blocks:
                    # Harness blocks use loop_index >= 1000 (see agent_v2._run_knowledge_harness).
                    # Wrap contiguous harness blocks in <post_analysis_knowledge_update>…</…>
                    # so the LLM sees them labeled as knowledge-base updates, not object-level work.
                    is_harness = (block.loop_index or 0) >= 1000
                    if is_harness and not in_knowledge_wrap:
                        system_parts.append("<post_analysis_knowledge_update>")
                        in_knowledge_wrap = True
                    elif (not is_harness) and in_knowledge_wrap:
                        system_parts.append("</post_analysis_knowledge_update>")
                        in_knowledge_wrap = False
                    # Don't truncate reasoning and content - show full text.
                    # The planner's own reasoning only, never a tool's.
                    thinking = _block_thinking(block, decision_reasoning, seen_decisions)
                    if thinking:
                        system_parts.append(f"Thinking: {thinking}")
                    
                    if block.content and block.content.strip():
                        system_parts.append(f"Response: {block.content.strip()}")
                    
                    # Add tool execution details if available
                    if block.tool_execution_id:
                        tool_execution = await self._load_tool_execution_for_context(block.tool_execution_id)
                        if tool_execution is not None:
                            tool_execution = (
                                await self._with_history_rows(
                                    {str(block.tool_execution_id): tool_execution},
                                    history_max_rows,
                                )
                            )[str(block.tool_execution_id)]
                        
                        if tool_execution:
                            tool_info = f"Tool: {tool_execution.tool_name}"
                            if tool_execution.tool_action:
                                tool_info += f" → {tool_execution.tool_action}"
                            tool_info += f" ({tool_execution.status})"
                            tool_info += tool_time_suffix(tool_execution)
                            
                
                            # Add widget/step information and data based on tool execution result
                            if tool_execution.status == 'success':
                                # Digest for create_widget results
                                if tool_execution.tool_name == 'create_widget' and tool_execution.result_json:
                                    result_json = tool_execution.result_json or {}
                                    widget_data = result_json.get('widget_data', {}) or {}
                                    columns = widget_data.get('columns', []) or []
                                    rows = widget_data.get('rows', []) or []
                                    col_names = [c.get('field') or c.get('headerName') for c in columns if (c.get('field') or c.get('headerName'))]
                                    row_count = len(rows)
                                    sample_row = None
                                    if allow_llm_see_data:
                                        preview = result_json.get('data_preview', {}) or {}
                                        preview_rows = preview.get('rows') or []
                                        if preview_rows:
                                            sample_row = preview_rows[0]
                                        elif rows:
                                            sample_row = rows[0]
                                    digest_parts = [f"{row_count} rows × {len(col_names)} cols"]
                                    if col_names:
                                        head_cols = ", ".join(col_names[:10])
                                        digest_parts.append(f"cols: {head_cols}{'…' if len(col_names) > 10 else ''}")
                                    if sample_row:
                                        try:
                                            digest_parts.append(f"top row: {json.dumps(sample_row)}")
                                        except Exception:
                                            pass
                                    tool_info += " - " + "; ".join(digest_parts)
                                # Digest for create_data results (same style as create_widget)
                                elif tool_execution.tool_name == 'create_data' and tool_execution.result_json:
                                    digest = _digest_data_result(tool_execution.result_json or {}, allow_llm_see_data, max_rows=history_max_rows)
                                    if digest:
                                        tool_info += " - " + digest
                                # Digest for describe_entity results: the entity plus the
                                # same shape/values digest create_data gets.
                                elif tool_execution.tool_name == 'describe_entity' and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    digest_parts = []
                                    if rj.get('title'):
                                        digest_parts.append(f"entity: {rj.get('title')}")
                                    digest = _digest_data_result(rj, allow_llm_see_data, applied_params=rj.get('applied_params') or None, max_rows=history_max_rows)
                                    if digest:
                                        digest_parts.append(digest)
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                # run_query: the query plus the shape/values digest,
                                # so a later turn knows a slice for these values
                                # already exists instead of re-running it.
                                elif tool_execution.tool_name == 'run_query' and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    digest_parts = []
                                    if rj.get('title'):
                                        digest_parts.append(f"ran query: {rj.get('title')}")
                                    digest = _digest_data_result(rj, allow_llm_see_data, applied_params=rj.get('applied_params') or None, max_rows=history_max_rows)
                                    if digest:
                                        digest_parts.append(digest)
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                elif tool_execution.tool_name == 'read_query' and tool_execution.result_json:
                                    digest = _digest_read_query(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name == 'describe_tables' and tool_execution.result_json:
                                    # Show table names extracted from schemas excerpt; fallback to query/arguments
                                    rj = tool_execution.result_json or {}
                                    names: list[str] = []
                                    try:
                                        import re
                                        excerpt = rj.get('schemas_excerpt') or ''
                                        names = re.findall(r'<table\s+[^>]*name="([^\"]+)"', excerpt)[:5]
                                    except Exception:
                                        names = []
                                    if not names:
                                        try:
                                            args = getattr(tool_execution, 'arguments_json', None) or {}
                                            q = args.get('query')
                                            if isinstance(q, list):
                                                names = [str(x) for x in q][:5]
                                            elif isinstance(q, str) and q.strip():
                                                names = [q.strip()]
                                        except Exception:
                                            pass
                                    if names:
                                        tool_info += f" - tables: {', '.join(names)}"
                                elif tool_execution.tool_name in ARTIFACT_DIGEST_TOOLS:
                                    digest = digest_artifact(tool_execution)
                                    if digest:
                                        tool_info += ' - ' + digest
                                elif tool_execution.tool_name == 'inspect_data' and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    digest_parts = []
                                    obs = rj.get('observation') or rj
                                    summary = obs.get('summary') or rj.get('summary')
                                    if summary:
                                        digest_parts.append(summary)
                                    if obs.get('success') is False or rj.get('success') is False:
                                        digest_parts.append("FAILED")
                                    # Its time comes from the generic tool_time_suffix on the
                                    # Tool line (one source, the row's duration_ms, for all tools).
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                elif tool_execution.tool_name in ('search_mcps', 'search_tools') and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    obs = rj.get('observation') or rj
                                    digest_parts = []
                                    summary = obs.get('summary') or ''
                                    if summary:
                                        digest_parts.append(summary)
                                    tools_list = obs.get('tools') or rj.get('tools') or []
                                    if tools_list:
                                        by_conn = {}
                                        for t in tools_list:
                                            conn_label = t.get('connection_name') or t.get('connection_id') or 'unknown'
                                            by_conn.setdefault(conn_label, []).append(t.get('name', '?'))
                                        for conn_label, names in by_conn.items():
                                            entry = f"{conn_label}: {', '.join(names[:5])}"
                                            if len(names) > 5:
                                                entry += f"… +{len(names)-5}"
                                            digest_parts.append(entry)
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                elif tool_execution.tool_name == 'execute_mcp' and tool_execution.result_json:
                                    digest = _digest_execute_mcp(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in ('search_instructions', 'create_instruction', 'edit_instruction') and tool_execution.result_json:
                                    digest = _digest_knowledge_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in EVAL_TOOL_NAMES and tool_execution.result_json:
                                    digest = _digest_eval_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in SUB_AGENT_TOOL_NAMES and tool_execution.result_json:
                                    digest = _digest_sub_agent_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in ('write_officejs_code', 'write_to_excel', 'read_excel_range', 'read_excel_as_csv') and tool_execution.result_json:
                                    digest = _digest_excel_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in ('create_scheduled_task', 'cancel_scheduled_task', 'edit_scheduled_task', 'create_watch', 'edit_watch') and tool_execution.result_json:
                                    digest = _digest_scheduled_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name == 'artifact_settings' and tool_execution.result_json:
                                    digest = _digest_artifact_settings_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in ('send_email', 'notify', 'react_to_message') and tool_execution.result_json:
                                    digest = _digest_notification_tool(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in ('write_csv', 'materialize') and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    obs = rj.get('observation') or rj
                                    digest_parts = []
                                    summary = obs.get('summary') or ''
                                    if summary:
                                        digest_parts.append(summary)
                                    fname = rj.get('file_name') or ''
                                    if fname:
                                        digest_parts.append(f"file: {fname}")
                                    fid = rj.get('file_id') or obs.get('file_id')
                                    if fid:
                                        digest_parts.append(f"file_id: {fid}")
                                    # Surface visualization IDs
                                    viz_ids = rj.get('created_visualization_ids') or []
                                    if viz_ids:
                                        digest_parts.append(f"visualization_ids: {viz_ids}")
                                    rc = obs.get('row_count') or rj.get('row_count')
                                    if rc:
                                        digest_parts.append(f"{rc} rows")
                                    cols = obs.get('columns') or rj.get('columns') or []
                                    if cols:
                                        digest_parts.append(f"columns: {cols}")
                                    # Include a data sample from execution log
                                    exec_log = rj.get('execution_log') or ''
                                    if exec_log and allow_llm_see_data:
                                        sample_lines = exec_log.strip().split('\n')[:8]
                                        digest_parts.append(f"sample:\n" + "\n".join(sample_lines))
                                    if obs.get('success') is False:
                                        digest_parts.append("FAILED")
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                elif tool_execution.tool_name == 'web_fetch' and tool_execution.result_json:
                                    rj = tool_execution.result_json or {}
                                    obs = rj.get('observation') or rj
                                    out = rj.get('output') or rj
                                    digest_parts = []
                                    title = out.get('title')
                                    if title:
                                        digest_parts.append(f'"{str(title)[:80]}"')
                                    summary = obs.get('summary') or ''
                                    if summary:
                                        digest_parts.append(summary)
                                    if digest_parts:
                                        tool_info += " - " + "; ".join(digest_parts)
                                elif tool_execution.tool_name == 'web_search':
                                    digest = _digest_web_search(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name == 'generate_image' and tool_execution.result_json:
                                    digest = _digest_generate_image(tool_execution)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.tool_name in _FILE_DIGEST_TOOLS and tool_execution.result_json:
                                    digest = _digest_file_tool(tool_execution, allow_llm_see_data)
                                    if digest:
                                        tool_info += " - " + digest
                                elif tool_execution.created_widget_id:
                                    # Only the title is used — project it instead of
                                    # loading the full Widget row.
                                    widget_title = (await self.db.execute(
                                        select(Widget.title).filter(Widget.id == tool_execution.created_widget_id)
                                    )).scalar_one_or_none()
                                    if widget_title is not None:
                                        tool_info += f" - Widget: '{widget_title}'"
                                    else:
                                        tool_info += f" - Widget #{tool_execution.created_widget_id}"

                                elif tool_execution.created_step_id:
                                    # Only the title is used — project it instead of
                                    # loading the full Step row (code + data blobs).
                                    step_title = (await self.db.execute(
                                        select(Step.title).filter(Step.id == tool_execution.created_step_id)
                                    )).scalar_one_or_none()
                                    if step_title is not None:
                                        tool_info += f" - Step: '{step_title}'"
                                    else:
                                        tool_info += f" - Step #{tool_execution.created_step_id}"
                                
                                elif tool_execution.result_summary:
                                    # Condense result summary
                                    summary = tool_execution.result_summary
                                    if len(summary) > 60:
                                        summary = summary[:60] + "..."
                                    tool_info += f" - {summary}"
                            
                            elif tool_execution.status == 'error' and tool_execution.error_message:
                                # Show condensed error
                                error = tool_execution.error_message
                                if len(error) > 50:
                                    error = error[:50] + "..."
                                tool_info += f" - Error: {error}"
                            
                            system_parts.append(tool_info)

                if in_knowledge_wrap:
                    system_parts.append("</post_analysis_knowledge_update>")
                    in_knowledge_wrap = False

                # If no blocks or content, fall back to completion.completion
                if not system_parts and completion.completion:
                    if isinstance(completion.completion, dict):
                        # Handle JSON completion format
                        content = completion.completion.get('content', '') or completion.completion.get('message', '')
                    else:
                        content = str(completion.completion)
                    
                    if content.strip():
                        system_parts.append(f"Response: {content.strip()}")
                
                if system_parts:
                    conversation.append({
                        'sort_ts': completion.created_at, 'is_event': False,
                        'kind': None,
                        'text': f"Assistant ({timestamp}): {' | '.join(system_parts)}",
                    })

        # Merge silent session events in by timestamp. Fetched by time-range
        # (not counted against max_messages) so they interleave chronologically
        # between the turns they fall between without stealing window slots.
        since_ts = conversation[0]['sort_ts'] if conversation else None
        for ev in await self._load_window_events(since_ts):
            ev_ts = ev.created_at.strftime("%H:%M") if getattr(ev, 'created_at', None) else None
            text = self._event_text(ev)
            if not text:
                continue
            conversation.append({
                'sort_ts': ev.created_at, 'is_event': True,
                'kind': getattr(ev, 'message_type', None),
                'text': f"Event ({ev_ts}): {text}" if ev_ts else f"Event: {text}",
            })
        conversation.sort(key=lambda e: e['sort_ts'])
        conversation = self._collapse_event_runs(conversation)

        def _line(e):
            txt = e['text']
            if e.get('is_event') and e.get('count', 1) > 1:
                txt += f" (×{e['count']})"
            return txt

        # Join all conversation parts
        conversation_text = (
            "\n".join(_line(e) for e in conversation)
            if conversation else "No conversation history available"
        )

        # Only truncate the entire final context if it's too long (like old agent.py approach)
        max_context_length = 8000  # Reasonable limit for LLM context
        if len(conversation_text) > max_context_length:
            conversation_text = conversation_text[:max_context_length] + "...\n[Context truncated due to length]"

        # Prepend the rolling compaction summary (historical context for turns
        # older than the detailed window) and the protected opening exchange.
        # Not counted against the window cap.
        if summary_text:
            head_lines = []
            for c in await self._protected_head_completions():
                text = self._plain_text_of(c)
                if text:
                    who = "User" if c.role == 'user' else "Assistant"
                    head_lines.append(f"{who}: {text[:300]}")
            prefix = "[Summary of earlier compacted turns]\n" + summary_text + "\n\n"
            if head_lines:
                prefix += "[Opening exchange]\n" + "\n".join(head_lines) + "\n\n"
            conversation_text = prefix + conversation_text

        return conversation_text

    async def build(
        self,
        max_messages: int = 20,
        role_filter: Optional[List[str]] = None,
        completion_ids: Optional[List[str]] = None,
    ) -> MessagesSection:
        """Build object-based messages section using the same data path as build_context.

        When `completion_ids` is given, exactly those completions are rendered
        (chronological order) with no compaction summary attached — used by
        ContextCompactionService to digest the turns being folded into the
        rolling summary."""
        from app.models.completion_block import CompletionBlock

        if getattr(self.organization, "withhold_unverified_company_content", False) is True:
            return MessagesSection(items=[])
        items: List[MessageItem] = []
        # (created_at, MessageItem) tuples so silent events can be merged in by
        # timestamp before we flatten to `items`.
        collected: List = []

        allow_llm_see_data = True
        if self.organization_settings:
            try:
                settings_dict = self.organization_settings.config
                allow_llm_see_data = settings_dict.get("allow_llm_see_data", {}).get("value", True)
            except Exception:
                allow_llm_see_data = False
        history_max_rows = self._history_max_rows(allow_llm_see_data)

        summary_text = None
        if completion_ids is not None:
            report_completions = (await self.db.execute(_not_sub_agent_child(
                select(Completion)
                .options(lazyload("*"))
                .filter(Completion.id.in_([str(cid) for cid in completion_ids]))
                .order_by(Completion.created_at.asc())
            ))).scalars().all()
            report_completions = list(report_completions)
        else:
            # Most-recent window only (was fetch-all + slice in Python),
            # scoped past the compaction watermark when one exists.
            # Queued prompts are not part of the conversation yet — they run later.
            summary_text, watermark_created_at = await self._compaction_state()
            completions_query = _not_sub_agent_child(
                select(Completion)
                .options(lazyload("*"))
                .filter(Completion.report_id == self.report.id)
                .filter(Completion.message_type != 'context_compaction')
                .filter(Completion.status != 'queued')
                # Silent session events are merged in by timestamp below so they
                # never consume the max_messages turn budget.
                .filter(Completion.role != EVENT_ROLE)
                .order_by(Completion.created_at.desc())
                .limit(max_messages + 1)
            )
            if watermark_created_at is not None:
                completions_query = completions_query.filter(Completion.created_at > watermark_created_at)
            report_completions = (await self.db.execute(completions_query)).scalars().all()
            report_completions = list(reversed(report_completions))

        trailing_user_excluded = bool(
            completion_ids is None and report_completions and report_completions[-1].role == 'user'
        )
        completions_to_process = (
            report_completions[:-1] if trailing_user_excluded else report_completions
        )

        if role_filter:
            completions_to_process = [c for c in completions_to_process if c.role in role_filter]

        # The compaction fold path asks for exactly these rows: every one of
        # them is about to fall behind the watermark, so none may be sliced
        # away here (they would vanish from history without being summarized).
        if completion_ids is None:
            completions_to_process = completions_to_process[-max_messages:]

        # Rows past the watermark that the live window could not show. They
        # are in neither the detailed window nor the summary, so the agent's
        # governor folds them (see MessagesSection.dropped_count).
        dropped_rows = 0
        if completion_ids is None and not role_filter and len(report_completions) > max_messages:
            try:
                count_query = _not_sub_agent_child(
                    select(func.count(Completion.id))
                    .filter(Completion.report_id == self.report.id)
                    .filter(Completion.message_type != 'context_compaction')
                    .filter(Completion.status != 'queued')
                    .filter(Completion.role != EVENT_ROLE)
                )
                if watermark_created_at is not None:
                    count_query = count_query.filter(Completion.created_at > watermark_created_at)
                total_rows = int((await self.db.execute(count_query)).scalar() or 0)
                dropped_rows = max(
                    total_rows - len(completions_to_process) - (1 if trailing_user_excluded else 0), 0
                )
            except Exception:
                dropped_rows = 0

        # Steering rows targeting a STILL-RUNNING completion reach the planner
        # via <steering_updates> — including them here too would duplicate
        # them as unanswered asks. Finished-run steers stay (labeled below).
        in_progress_system_ids = {
            str(c.id) for c in report_completions
            if c.role == 'system' and c.status == 'in_progress'
        }
        completions_to_process = [
            c for c in completions_to_process
            if not (
                c.role == 'user'
                and getattr(c, 'message_type', None) == 'steering'
                and str(getattr(c, 'parent_id', None)) in in_progress_system_ids
            )
        ]

        # =========================
        # Batch-load mentions for all user messages to avoid N+1 queries
        # =========================
        user_completion_ids: List[str] = [str(c.id) for c in completions_to_process if c.role == 'user']
        attachments_map = await self._attachments_by_completion(user_completion_ids)
        mentions_by_completion: Dict[str, List[Mention]] = {}
        file_ids: set[str] = set()
        ds_ids: set[str] = set()
        tbl_ids: set[str] = set()
        ent_ids: set[str] = set()

        if user_completion_ids:
            mentions_q = await self.db.execute(
                select(Mention).where(Mention.completion_id.in_(user_completion_ids))
            )
            all_mentions: List[Mention] = mentions_q.scalars().all()
            for m in all_mentions:
                cid = str(getattr(m, 'completion_id', ''))
                mentions_by_completion.setdefault(cid, []).append(m)
                try:
                    if m.type == MentionType.FILE:
                        file_ids.add(str(m.object_id))
                    elif m.type == MentionType.DATA_SOURCE:
                        ds_ids.add(str(m.object_id))
                    elif m.type == MentionType.TABLE:
                        tbl_ids.add(str(m.object_id))
                    elif m.type == MentionType.ENTITY:
                        ent_ids.add(str(m.object_id))
                except Exception:
                    continue
            # Only objects this reader may open are described from their row;
            # any other mention renders as its own text.
            usable = await self._usable_mentions(all_mentions)
            ds_ids = {i for i in ds_ids if (MentionType.DATA_SOURCE.value, i) in usable}
            tbl_ids = {i for i in tbl_ids if (MentionType.TABLE.value, i) in usable}
            ent_ids = {i for i in ent_ids if (MentionType.ENTITY.value, i) in usable}

        # Batch-load referenced objects by type (up to 4 queries)
        file_map: Dict[str, Any] = {}
        ds_map: Dict[str, Any] = {}
        tbl_map: Dict[str, Any] = {}
        ent_map: Dict[str, Any] = {}

        if file_ids:
            try:
                rows = await self.db.execute(select(File).where(File.id.in_(list(file_ids))))
                for f in rows.scalars().all():
                    file_map[str(getattr(f, 'id', ''))] = f
            except Exception:
                pass
        # Mention ids are client-supplied: resolve them only inside this
        # conversation's organization. An id from elsewhere stays unresolved
        # and renders as the mention's own text.
        _mention_org_id = str(
            getattr(self.organization, 'id', None)
            or getattr(self.report, 'organization_id', None)
            or ''
        )
        if ds_ids:
            try:
                # Only ds.id and ds.name are read downstream — suppress the
                # model-level lazy="selectin" cascade (reports → widgets/
                # queries/completions/…) that would otherwise fire per row.
                rows = await self.db.execute(
                    select(DataSource).where(
                        DataSource.id.in_(list(ds_ids)),
                        DataSource.organization_id == _mention_org_id,
                    )
                    .options(lazyload("*"))
                )
                for ds in rows.scalars().all():
                    ds_map[str(getattr(ds, 'id', ''))] = ds
            except Exception:
                pass
        if tbl_ids:
            try:
                rows = await self.db.execute(
                    select(DataSourceTable)
                    .join(DataSource, DataSource.id == DataSourceTable.datasource_id)
                    .where(
                        DataSourceTable.id.in_(list(tbl_ids)),
                        DataSource.organization_id == _mention_org_id,
                    )
                )
                for t in rows.scalars().all():
                    tbl_map[str(getattr(t, 'id', ''))] = t
                    try:
                        # Opportunistically collect data source ids from tables to show DS name
                        ds_id = str(getattr(t, 'data_source_id', '') or '')
                        if ds_id:
                            ds_ids.add(ds_id)
                    except Exception:
                        pass
                # If we discovered new ds_ids from tables, try to fill missing ones
                missing_ds = [x for x in ds_ids if x not in ds_map]
                if missing_ds:
                    rows2 = await self.db.execute(
                        select(DataSource).where(
                            DataSource.id.in_(missing_ds),
                            DataSource.organization_id == _mention_org_id,
                        )
                        .options(lazyload("*"))
                    )
                    for ds in rows2.scalars().all():
                        ds_map[str(getattr(ds, 'id', ''))] = ds
            except Exception:
                pass
        if ent_ids:
            try:
                rows = await self.db.execute(
                    select(Entity).where(
                        Entity.id.in_(list(ent_ids)),
                        Entity.organization_id == _mention_org_id,
                    )
                )
                for e in rows.scalars().all():
                    ent_map[str(getattr(e, 'id', ''))] = e
            except Exception:
                pass

        # Prefetch blocks + their tool executions for every system completion in
        # ONE pair of queries. This loop previously issued a query per system
        # completion (its blocks) and another per block (its ToolExecution), and
        # the whole builder re-runs on every planner iteration — so the cost grew
        # with the conversation and was paid again each step.
        blocks_by_completion: Dict[str, list] = {}
        tool_exec_by_id: Dict[str, Any] = {}
        decision_reasoning: Dict[str, str] = {}
        system_completion_ids = [
            str(c.id) for c in completions_to_process if getattr(c, 'role', None) == 'system'
        ]
        if system_completion_ids:
            try:
                rows = await self.db.execute(
                    select(CompletionBlock)
                    .filter(CompletionBlock.completion_id.in_(system_completion_ids))
                    .order_by(CompletionBlock.block_index.asc())
                )
                for blk in rows.scalars().all():
                    blocks_by_completion.setdefault(str(blk.completion_id), []).append(blk)
            except Exception:
                blocks_by_completion = {}
            decision_reasoning = await _planner_reasoning_by_decision(
                self.db, [b for blks in blocks_by_completion.values() for b in blks]
            )

            tool_exec_ids = [
                str(b.tool_execution_id)
                for blks in blocks_by_completion.values()
                for b in blks
                if getattr(b, 'tool_execution_id', None)
            ]
            if tool_exec_ids or system_completion_ids:
                try:
                    tool_exec_by_id = await self._load_tool_executions_for_context(
                        tool_exec_ids,
                        completion_ids=(
                            system_completion_ids
                            if completion_ids is None and self.use_durable_transcript
                            else None
                        ),
                    )
                except Exception:
                    tool_exec_by_id = {}
                tool_exec_by_id = await self._with_history_rows(
                    tool_exec_by_id, history_max_rows
                )

        # The live planner consumes provider-native tool turns below. The
        # rolling compactor intentionally uses the textual fold path instead,
        # so give only that path the exact bounded observations captured at
        # execution time. Prefer the newest fold candidates when the global
        # budget is exhausted; older tools still retain their existing digest.
        compaction_observations: Dict[str, str] = {}
        if completion_ids is not None:
            remaining_observation_chars = (
                _COMPACTION_OBSERVATION_MAX_CHARS_TOTAL
            )
            for completion in reversed(completions_to_process):
                blocks = blocks_by_completion.get(str(completion.id), [])
                for block in reversed(blocks):
                    execution_id = str(
                        getattr(block, "tool_execution_id", "") or ""
                    )
                    tool_execution = tool_exec_by_id.get(execution_id)
                    rendered = (
                        _compaction_observation_text(tool_execution, allow_llm_see_data)
                        if tool_execution is not None
                        else ""
                    )
                    if not rendered or execution_id in compaction_observations:
                        continue
                    if remaining_observation_chars <= 1:
                        break
                    if len(rendered) > remaining_observation_chars:
                        rendered = (
                            rendered[: remaining_observation_chars - 1] + "…"
                        )
                    compaction_observations[execution_id] = rendered
                    remaining_observation_chars -= len(rendered)
                if remaining_observation_chars <= 1:
                    break

        # Reuse the exact same bounded projections already fetched for message
        # history to build provider-native tool turns. On the live path those
        # represented tool lines are omitted from the XML conversation below,
        # preventing prompt duplication. Compaction builds keep their original
        # full text because they do not feed AgentV2's transcript.
        if completion_ids is None and self.use_durable_transcript:
            try:
                from app.ai.context.durable_transcript import build_durable_transcript

                (
                    self._durable_transcript,
                    self._durable_tool_execution_ids,
                ) = build_durable_transcript(
                    completions=[
                        c for c in completions_to_process
                        if str(getattr(c, "id", "")) not in self.durable_exclude_completion_ids
                    ],
                    blocks_by_completion=blocks_by_completion,
                    tool_exec_by_id=tool_exec_by_id,
                    allow_llm_see_data=allow_llm_see_data,
                    digest_prior_results=self.durable_digest_prior_results,
                )
            except Exception:
                from app.ai.context.transcript import Transcript

                self._durable_transcript = Transcript()
                self._durable_tool_execution_ids = set()

        for completion in completions_to_process:
            ts = completion.created_at.strftime("%H:%M") if getattr(completion, 'created_at', None) else None
            if completion.role == 'user':
                content = completion.prompt.get('content', '') if completion.prompt else ''
                if content and content.strip():
                    # Prefer persisted mentions over prompt payload for display
                    mentions_str = None
                    try:
                        cid = str(getattr(completion, 'id', ''))
                        mlist = mentions_by_completion.get(cid, [])
                        if mlist:
                            parts: List[str] = []
                            for m in mlist:
                                try:
                                    if m.type == MentionType.DATA_SOURCE:
                                        ds = ds_map.get(str(m.object_id))
                                        name = getattr(ds, 'name', None) or m.mention_content
                                        parts.append(str(name))
                                    elif m.type == MentionType.TABLE:
                                        t = tbl_map.get(str(m.object_id))
                                        if t:
                                            ds_name = None
                                            try:
                                                ds_name = getattr(ds_map.get(str(getattr(t, 'data_source_id', ''))), 'name', None)
                                            except Exception:
                                                ds_name = None
                                            tname = getattr(t, 'name', None) or m.mention_content
                                            if ds_name:
                                                parts.append(f"{tname} (Table in Data Source: {ds_name})")
                                            else:
                                                parts.append(f"{tname} (Table)")
                                        else:
                                            parts.append(m.mention_content)
                                    elif m.type == MentionType.ENTITY:
                                        e = ent_map.get(str(m.object_id))
                                        title = getattr(e, 'title', None) or m.mention_content
                                        cols_preview: List[str] = []
                                        rows_count: Optional[int] = None
                                        try:
                                            data_json = getattr(e, 'data', None) or {}
                                            if isinstance(data_json, dict):
                                                cols = data_json.get('columns')
                                                if isinstance(cols, list):
                                                    for c in cols:
                                                        if isinstance(c, dict):
                                                            n = c.get('field') or c.get('headerName') or c.get('name')
                                                            if n:
                                                                cols_preview.append(str(n))
                                                        else:
                                                            cols_preview.append(str(c))
                                                info = data_json.get('info')
                                                rows = data_json.get('rows')
                                                if isinstance(info, dict) and isinstance(info.get('total_rows'), int):
                                                    rows_count = info.get('total_rows')
                                                elif isinstance(rows, list):
                                                    rows_count = len(rows)
                                        except Exception:
                                            pass
                                        extras: List[str] = ["Entity from Catalog"]
                                        if cols_preview:
                                            extras.append(f"cols: {','.join(cols_preview[:3])}")
                                        if rows_count is not None:
                                            extras.append(f"rows: {rows_count}")
                                        parts.append(f"{title} (" + ", ".join(extras) + ")")
                                    elif m.type == MentionType.FILE:
                                        fobj = file_map.get(str(m.object_id))
                                        fname = getattr(fobj, 'filename', None) or m.mention_content
                                        parts.append(str(fname))
                                except Exception:
                                    continue
                            if parts:
                                mentions_str = ", ".join(parts[:8]) + ("…" if len(parts) > 8 else "")
                    except Exception:
                        mentions_str = None
                    text = content.strip()
                    # Steering rows chronologically FOLLOW the assistant answer
                    # that already incorporated them — label them so they don't
                    # read as new, unanswered requests.
                    if getattr(completion, 'message_type', None) == 'steering':
                        text = "[steered mid-run — already handled in the assistant turn above] " + text
                    atts = attachments_map.get(str(getattr(completion, 'id', '')))
                    if atts:
                        text += "\n[attached: " + "; ".join(atts) + "]"
                    collected.append((completion.created_at, MessageItem(role="user", timestamp=ts, text=text, mentions=mentions_str)))
            elif completion.role == EVENT_ROLE:
                # Only reached on the compaction fold path (completion_ids given);
                # the live window excludes events from the query and merges them
                # in by timestamp below. Fold only DURABLE events into the summary
                # — ephemeral ones fall behind the watermark and vanish, because
                # the state they describe already lives in another context section.
                if completion_ids is not None and is_event_kind_durable(getattr(completion, 'message_type', '') or ''):
                    ev_text = self._event_text(completion)
                    if ev_text:
                        collected.append((completion.created_at, MessageItem(role="event", timestamp=ts, text=ev_text)))
            elif completion.role == 'system':
                # Aggregate blocks like build_context
                blocks = blocks_by_completion.get(str(completion.id), [])
                system_parts: List[str] = []
                seen_decisions: set = set()
                in_knowledge_wrap = False
                live_turn = bool(
                    completion_ids is None
                    and self.use_durable_transcript
                    and self.live_completion_id
                    and str(completion.id) == str(self.live_completion_id)
                )
                for block in blocks:
                    is_harness = (block.loop_index or 0) >= 1000
                    if is_harness and not in_knowledge_wrap:
                        system_parts.append("<post_analysis_knowledge_update>")
                        in_knowledge_wrap = True
                    elif (not is_harness) and in_knowledge_wrap:
                        system_parts.append("</post_analysis_knowledge_update>")
                        in_knowledge_wrap = False
                    # The planner's own reasoning only, never a tool's.
                    thinking = (
                        "" if live_turn
                        else _block_thinking(block, decision_reasoning, seen_decisions)
                    )
                    if thinking:
                        system_parts.append(f"Thinking: {thinking}")
                    if block.content and block.content.strip():
                        system_parts.append(f"Response: {block.content.strip()}")
                    if (
                        block.tool_execution_id
                        and not (
                            completion_ids is None
                            and self.use_durable_transcript
                            and str(block.tool_execution_id)
                            in self._durable_tool_execution_ids
                        )
                    ):
                        tool_execution = tool_exec_by_id.get(str(block.tool_execution_id))
                        if tool_execution:
                            tool_info = f"Tool: {tool_execution.tool_name}"
                            if tool_execution.tool_action:
                                tool_info += f" → {tool_execution.tool_action}"
                            tool_info += f" ({tool_execution.status})"
                            tool_info += tool_time_suffix(tool_execution)
                            if tool_execution.status == 'success' and tool_execution.tool_name == 'create_widget' and tool_execution.result_json:
                                result_json = tool_execution.result_json or {}
                                widget_data = result_json.get('widget_data', {}) or {}
                                columns = widget_data.get('columns', []) or []
                                rows = widget_data.get('rows', []) or []
                                col_names = [c.get('field') or c.get('headerName') for c in columns if (c.get('field') or c.get('headerName'))]
                                row_count = len(rows)
                                digest_parts = [f"{row_count} rows × {len(col_names)} cols"]
                                if col_names:
                                    head_cols = ", ".join(col_names[:10])
                                    digest_parts.append(f"cols: {head_cols}{'…' if len(col_names) > 10 else ''}")
                                if allow_llm_see_data:
                                    preview = result_json.get('data_preview', {}) or {}
                                    preview_rows = preview.get('rows') or []
                                    sample_row = preview_rows[0] if preview_rows else (rows[0] if rows else None)
                                    if sample_row:
                                        try:
                                            digest_parts.append(f"top row: {json.dumps(sample_row)}")
                                        except Exception:
                                            pass
                                tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.status == 'success' and tool_execution.tool_name == 'create_data' and tool_execution.result_json:
                                digest = _digest_data_result(tool_execution.result_json or {}, allow_llm_see_data, max_rows=history_max_rows)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.status == 'success' and tool_execution.tool_name == 'describe_entity' and tool_execution.result_json:
                                # Digest for describe_entity results: the entity plus the
                                # same shape/values digest create_data gets.
                                rj = tool_execution.result_json or {}
                                digest_parts = []
                                if rj.get('title'):
                                    digest_parts.append(f"entity: {rj.get('title')}")
                                digest = _digest_data_result(rj, allow_llm_see_data, applied_params=rj.get('applied_params') or None, max_rows=history_max_rows)
                                if digest:
                                    digest_parts.append(digest)
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.status == 'success' and tool_execution.tool_name == 'run_query' and tool_execution.result_json:
                                # run_query: the query plus the shape/values digest.
                                rj = tool_execution.result_json or {}
                                digest_parts = []
                                if rj.get('title'):
                                    digest_parts.append(f"ran query: {rj.get('title')}")
                                digest = _digest_data_result(rj, allow_llm_see_data, applied_params=rj.get('applied_params') or None, max_rows=history_max_rows)
                                if digest:
                                    digest_parts.append(digest)
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.status == 'success' and tool_execution.tool_name == 'read_query' and tool_execution.result_json:
                                digest = _digest_read_query(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.status == 'success' and tool_execution.tool_name == 'describe_tables' and tool_execution.result_json:
                                # Show table names extracted from schemas excerpt; fallback to query/arguments
                                rj = tool_execution.result_json or {}
                                names: list[str] = []
                                try:
                                    import re
                                    excerpt = rj.get('schemas_excerpt') or ''
                                    names = re.findall(r'<table\s+[^>]*name=\"([^\\\"]+)\"', excerpt)[:5]
                                except Exception:
                                    names = []
                                if not names:
                                    try:
                                        args = getattr(tool_execution, 'arguments_json', None) or {}
                                        q = args.get('query')
                                        if isinstance(q, list):
                                            names = [str(x) for x in q][:5]
                                        elif isinstance(q, str) and q.strip():
                                            names = [q.strip()]
                                    except Exception:
                                        pass
                                if names:
                                    tool_info += f" - tables: {', '.join(names)}"
                            elif tool_execution.tool_name in ARTIFACT_DIGEST_TOOLS:
                                digest = digest_artifact(tool_execution)
                                if digest:
                                    tool_info += ' - ' + digest
                            elif tool_execution.tool_name == 'inspect_data' and tool_execution.result_json:
                                rj = tool_execution.result_json or {}
                                digest_parts = []
                                obs = rj.get('observation') or rj
                                summary = obs.get('summary') or rj.get('summary')
                                if summary:
                                    digest_parts.append(summary)
                                if obs.get('success') is False or rj.get('success') is False:
                                    digest_parts.append("FAILED")
                                # Its time comes from the generic tool_time_suffix on the
                                # Tool line (one source, the row's duration_ms, for all tools).
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.tool_name in ('search_mcps', 'search_tools') and tool_execution.result_json:
                                rj = tool_execution.result_json or {}
                                obs = rj.get('observation') or rj
                                digest_parts = []
                                summary = obs.get('summary') or ''
                                if summary:
                                    digest_parts.append(summary)
                                tools_list = obs.get('tools') or rj.get('tools') or []
                                if tools_list:
                                    by_conn = {}
                                    for t in tools_list:
                                        conn_label = t.get('connection_name') or t.get('connection_id') or 'unknown'
                                        by_conn.setdefault(conn_label, []).append(t.get('name', '?'))
                                    for conn_label, names in by_conn.items():
                                        entry = f"{conn_label}: {', '.join(names[:5])}"
                                        if len(names) > 5:
                                            entry += f"… +{len(names)-5}"
                                        digest_parts.append(entry)
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.tool_name == 'execute_mcp' and tool_execution.result_json:
                                digest = _digest_execute_mcp(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in ('search_instructions', 'create_instruction', 'edit_instruction') and tool_execution.result_json:
                                digest = _digest_knowledge_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in EVAL_TOOL_NAMES and tool_execution.result_json:
                                digest = _digest_eval_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in ('write_officejs_code', 'write_to_excel', 'read_excel_range', 'read_excel_as_csv') and tool_execution.result_json:
                                digest = _digest_excel_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in ('create_scheduled_task', 'cancel_scheduled_task', 'edit_scheduled_task', 'create_watch', 'edit_watch') and tool_execution.result_json:
                                digest = _digest_scheduled_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name == 'artifact_settings' and tool_execution.result_json:
                                digest = _digest_artifact_settings_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in ('send_email', 'notify', 'react_to_message') and tool_execution.result_json:
                                digest = _digest_notification_tool(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name in ('write_csv', 'materialize') and tool_execution.result_json:
                                rj = tool_execution.result_json or {}
                                obs = rj.get('observation') or rj
                                digest_parts = []
                                summary = obs.get('summary') or ''
                                if summary:
                                    digest_parts.append(summary)
                                fname = rj.get('file_name') or ''
                                if fname:
                                    digest_parts.append(f"file: {fname}")
                                fid = rj.get('file_id') or obs.get('file_id')
                                if fid:
                                    digest_parts.append(f"file_id: {fid}")
                                # Surface visualization IDs
                                viz_ids = rj.get('created_visualization_ids') or []
                                if viz_ids:
                                    digest_parts.append(f"visualization_ids: {viz_ids}")
                                rc = obs.get('row_count') or rj.get('row_count')
                                if rc:
                                    digest_parts.append(f"{rc} rows")
                                cols = obs.get('columns') or rj.get('columns') or []
                                if cols:
                                    digest_parts.append(f"columns: {cols}")
                                # Include a data sample from execution log
                                exec_log = rj.get('execution_log') or ''
                                if exec_log and allow_llm_see_data:
                                    sample_lines = exec_log.strip().split('\n')[:8]
                                    digest_parts.append(f"sample:\n" + "\n".join(sample_lines))
                                if obs.get('success') is False:
                                    digest_parts.append("FAILED")
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.tool_name == 'web_fetch' and tool_execution.result_json:
                                rj = tool_execution.result_json or {}
                                obs = rj.get('observation') or rj
                                out = rj.get('output') or rj
                                digest_parts = []
                                title = out.get('title')
                                if title:
                                    digest_parts.append(f'"{str(title)[:80]}"')
                                summary = obs.get('summary') or ''
                                if summary:
                                    digest_parts.append(summary)
                                if digest_parts:
                                    tool_info += " - " + "; ".join(digest_parts)
                            elif tool_execution.tool_name == 'web_search':
                                digest = _digest_web_search(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.tool_name == 'generate_image' and tool_execution.result_json:
                                digest = _digest_generate_image(tool_execution)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.status == 'success' and tool_execution.tool_name in _FILE_DIGEST_TOOLS and tool_execution.result_json:
                                digest = _digest_file_tool(tool_execution, allow_llm_see_data)
                                if digest:
                                    tool_info += " - " + digest
                            elif tool_execution.status == 'error' and tool_execution.error_message:
                                error = tool_execution.error_message
                                if len(error) > 50:
                                    error = error[:50] + "..."
                                tool_info += f" - Error: {error}"
                            compact_observation = compaction_observations.get(
                                str(block.tool_execution_id)
                            )
                            if compact_observation:
                                tool_info += (
                                    " | Model-visible result: "
                                    + compact_observation
                                )
                            system_parts.append(tool_info)
                if in_knowledge_wrap:
                    system_parts.append("</post_analysis_knowledge_update>")
                    in_knowledge_wrap = False
                if not system_parts and completion.completion:
                    if isinstance(completion.completion, dict):
                        content = completion.completion.get('content', '') or completion.completion.get('message', '')
                    else:
                        content = str(completion.completion)
                    if content.strip():
                        system_parts.append(f"Response: {content.strip()}")
                if system_parts:
                    collected.append((completion.created_at, MessageItem(role="system", timestamp=ts, text=" | ".join(system_parts))))

        # Merge silent session events into the live window by timestamp. Fetched
        # by time-range (not counted against max_messages), LLM-visible kinds
        # only. On the compaction fold path events were already handled in-loop.
        if completion_ids is None:
            since_ts = collected[0][0] if collected else None
            for ev in await self._load_window_events(since_ts):
                ev_ts = ev.created_at.strftime("%H:%M") if getattr(ev, 'created_at', None) else None
                ev_text = self._event_text(ev)
                if ev_text:
                    collected.append((ev.created_at, MessageItem(
                        role="event", timestamp=ev_ts, text=ev_text,
                        mentions=(getattr(ev, 'message_type', None) or None),
                    )))

        collected.sort(key=lambda t: t[0])
        # Collapse consecutive same-kind events (kind carried on `mentions`).
        entries = [{
            'sort_ts': ts_, 'is_event': mi.role == 'event',
            'kind': (mi.mentions if mi.role == 'event' else None), 'mi': mi,
        } for ts_, mi in collected]
        merged = self._collapse_event_runs(entries)
        for e in merged:
            mi = e['mi']
            if e.get('is_event'):
                # Strip the kind we stashed on `mentions`; append any ×N suffix.
                suffix = f" (×{e['count']})" if e.get('count', 1) > 1 else ""
                items.append(MessageItem(role="event", timestamp=mi.timestamp, text=mi.text + suffix))
            else:
                items.append(mi)

        # Protected opening exchange: once a watermark exists those rows sit
        # behind it (excluded by the window query) — prepend them so the first
        # ask is always in context. Minification compresses them naturally.
        if (summary_text is not None or dropped_rows > 0) and completion_ids is None:
            head_items: List[MessageItem] = []
            shown_ids = {str(c.id) for c in completions_to_process}
            for c in await self._protected_head_completions():
                if str(c.id) in shown_ids:
                    continue  # still inside the detailed window
                text = self._plain_text_of(c)
                if text:
                    head_items.append(MessageItem(
                        role=c.role,
                        timestamp=c.created_at.strftime("%H:%M") if c.created_at else None,
                        text=text,
                    ))
            items = head_items + items
            return MessagesSection(
                items=items, history_summary=summary_text,
                head_count=len(head_items), dropped_count=dropped_rows,
            )

        return MessagesSection(items=items, history_summary=summary_text, dropped_count=dropped_rows)
    
    async def get_message_count(self, role_filter: Optional[List[str]] = None) -> int:
        """Get total number of messages for this report."""
        query = select(func.count(Completion.id)).filter(Completion.report_id == self.report.id)
        
        if role_filter:
            query = query.filter(Completion.role.in_(role_filter))
            
        result = await self.db.execute(query)
        return int(result.scalar_one() or 0)
    
    async def render(self, max_messages: int = 10) -> str:
        """Render a human-readable view of message context."""
        total_count = await self.get_message_count()
        
        parts = [
            f"Message Context: {total_count} total messages",
            "=" * 40
        ]
        
        if total_count == 0:
            parts.append("\nNo messages in conversation")
            return "\n".join(parts)
        
        # Get recent messages
        report_completions = await self.db.execute(_not_sub_agent_child(
            select(Completion)
            .options(lazyload("*"))
            .filter(Completion.report_id == self.report.id)
            .order_by(Completion.created_at.desc())
            .limit(max_messages)
        ))
        recent_messages = report_completions.scalars().all()
        
        if recent_messages:
            parts.append(f"\nRecent {len(recent_messages)} messages:")
            for i, msg in enumerate(reversed(recent_messages)):
                timestamp = msg.created_at.strftime("%H:%M:%S")
                content_preview = (
                    msg.prompt['content'][:100] if msg.role == 'user' 
                    else msg.completion['content'][:100]
                )
                parts.append(f"  {i+1}. [{timestamp}] {msg.role}: {content_preview}...")
        
        return "\n".join(parts)


# --- Python equivalents of the in-SQL result projections -------------------
# Encrypted result_json is opaque to SQL, so the few enveloped rows are
# hydrated through the ORM and projected here instead. These must produce the
# same shape as the SQL above: conversation history has to read identically
# whether or not payload encryption is switched on.

_CREATE_DATA_PROJECTED_FIELDS = (
    "success", "data_preview", "stats", "data_model", "view",
    "created_visualization_ids", "query_id", "query_timings",
    "codegen_ms", "execution_ms", "errors",
)


def _project_create_data_result(result_json: Any) -> Dict[str, Any]:
    """Bound a create_data result to its history digest (mirrors the SQL)."""
    source = result_json if isinstance(result_json, dict) else {}
    projection = {
        field: source[field]
        for field in _CREATE_DATA_PROJECTED_FIELDS
        if source.get(field) is not None
    }

    data = source.get("data")
    data = data if isinstance(data, dict) else {}
    rows = data.get("rows")
    rows = rows if isinstance(rows, list) else None
    columns = data.get("columns")

    preview = projection.get("data_preview")
    preview = dict(preview) if isinstance(preview, dict) else {}
    if not preview.get("columns") and isinstance(columns, list):
        preview["columns"] = columns
    if not preview.get("rows") and not preview.get("data_hidden") and rows:
        # Historical digest contract: show only the first result row (never
        # when the run hid data from the model).
        preview["rows"] = [rows[0]]
    if preview.get("row_count") is None and rows is not None:
        preview["row_count"] = len(rows)
    if preview:
        projection["data_preview"] = preview
    return projection


def _project_read_query_result(result_json: Any) -> Dict[str, Any]:
    """Bound a read_query result to its history digest (mirrors the SQL)."""
    source = result_json if isinstance(result_json, dict) else {}
    results = source.get("results")
    items = results if isinstance(results, list) else [None]

    projected_items: List[Dict[str, Any]] = []
    for entry in items:
        entry = entry if isinstance(entry, dict) else {}
        item = {
            key: entry[key] if entry.get(key) is not None else source.get(key)
            for key in ("query_id", "visualization_id", "title", "data_preview", "error")
        }
        if any(value is not None for value in item.values()):
            projected_items.append(item)

    return {
        "success": source.get("success"),
        "results": projected_items,
        "errors": source.get("errors"),
    }
