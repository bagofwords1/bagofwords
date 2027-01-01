"""The judge of live answers: gathers a finished run's evidence, asks the
questions in app/ai/agents/judge/checks.py and stores what it finds.

One run costs one small call (the first look). A second call, with a chat
model that can explain, happens only when the first look found a problem, the
run shows a warning sign, the user gave it a thumbs down or corrected it, or
it was picked at random.

Everything is read back from the database by run id, so the same code judges
the run that just finished, the previous run the user is now correcting, and a
run that got a thumbs down a day later. Nothing here ever raises into a run.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.agents.judge import checks as C
from app.ai.agents.judge.judge import judge_model_allowed
from app.ai.llm.pii.context import pii_context
from app.core.fire_and_forget import spawn
from app.models.agent_execution import AgentExecution, execution_exposed_agents
from app.models.completion import Completion
from app.models.completion_feedback import CompletionFeedback
from app.models.context_snapshot import ContextSnapshot
from app.models.judge import JudgeQuestion, RunJudgeCheck, RunJudgement
from app.models.plan_decision import PlanDecision
from app.models.report import Report
from app.models.tool_execution import ToolExecution
from app.services.memory_privacy import MEMORY_TOOL_NAMES

logger = logging.getLogger(__name__)

SETTING_ENABLED = "enable_llm_judgement"
SETTING_FIRST, SETTING_SECOND = "judge_first_model_id", "judge_second_model_id"
SETTING_RECHECK = "judge_recheck_percent"
DEFAULT_RECHECK_PERCENT = 2
SCOPE_FIRST, SCOPE_SECOND = "judge.checks", "judge.second_look"

# How much of a run the judge reads. Every part is clipped and says so, so a
# cut text is never mistaken for a missing one.
MAX_REQUEST, MAX_ANSWER = 4000, 8000
MAX_EARLIER, MAX_EARLIER_CHARS = 6, 800
MAX_INSTRUCTIONS, MAX_INSTRUCTION = 12000, 1500
MAX_STEPS, MAX_QUERY, MAX_ARGS, MAX_RESULT = 15, 1500, 600, 1500
MAX_ROWS = 15
DECISION_TIMEOUT_MS = 20_000
# The previous run's judgement may still be on its way when the user replies.
PREVIOUS_WAIT = (0, 5, 15)


@dataclass
class Models:
    first: Any = None      # a decision model or a chat model
    second: Any = None     # always a chat model


@dataclass
class Evidence:
    """One run, as the judge reads it."""
    run_id: str
    organization_id: str
    report_id: Optional[str]
    head_id: Optional[str]
    user_id: Optional[str]
    status: str
    is_eval: bool
    agent_model: Optional[str]
    harness_id: Optional[str]
    agent_ids: List[str]
    state: str = ""
    has_answer: bool = False
    step_ids: List[str] = field(default_factory=list)
    outcomes: List[Optional[str]] = field(default_factory=list)
    instruction_versions: List[dict] = field(default_factory=list)
    previous_run_id: Optional[str] = None
    request: str = ""
    reply_id: Optional[str] = None
    # The run read someone's private connection: its words stay on it.
    private: bool = False


def _clip(text: Any, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + f" … [cut, {len(text) - limit} more characters]"


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _message(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("content") or value.get("text") or ""
    return str(value or "").strip()


# ── reading a run ────────────────────────────────────────────────────────

def _rows_text(result: Any) -> str:
    """A sample of the rows a step returned, with how many there were."""
    if not isinstance(result, dict):
        return ""
    data = result.get("data") if isinstance(result.get("data"), dict) else result.get("data_preview")
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return ""
    stats = result.get("stats") if isinstance(result.get("stats"), dict) else {}
    total = stats.get("total_rows") if isinstance(stats.get("total_rows"), int) else len(rows)
    shown = []
    used = 0
    for row in rows[:MAX_ROWS]:
        line = _dump(row)
        if used + len(line) > MAX_RESULT and shown:
            break
        shown.append(_clip(line, MAX_RESULT))
        used += len(line)
    head = f"Returned {total} row(s)" + (f", first {len(shown)} shown:" if len(shown) < total else ":" if shown else ".")
    return "\n".join([head, *shown])


def _queries(result: Any) -> List[str]:
    if not isinstance(result, dict):
        return []
    out = [str(q["sql"]) for q in result.get("query_timings") or [] if isinstance(q, dict) and q.get("sql")]
    if not out:
        for q in result.get("executed_queries") or []:
            text = q.get("sql") or q.get("query") if isinstance(q, dict) else q
            if text:
                out.append(str(text))
    return list(dict.fromkeys(" ".join(q.split()) for q in out))


def _step_text(n: int, te: ToolExecution) -> str:
    title = f"## Step {n}: {te.tool_name}" + (f" / {te.tool_action}" if te.tool_action else "")
    lines = [f"{title} ({te.outcome or te.status})"]
    if te.tool_name in MEMORY_TOOL_NAMES:
        # A person's memory is private to them, and the judge's words are not.
        return lines[0] + "\n(private memory; content not shown)"
    if te.arguments_json:
        lines.append(f"Input: {_clip(_dump(te.arguments_json), MAX_ARGS)}")
    queries = _queries(te.result_json)
    lines += [f"Query: {_clip(q, MAX_QUERY)}" for q in queries[:4]]
    if len(queries) > 4:
        lines.append(f"({len(queries) - 4} more queries not shown)")
    if te.error_message:
        lines.append(f"Error: {_clip(te.error_message, 600)}")
    rows = _rows_text(te.result_json)
    if rows:
        lines.append(rows)
    elif te.result_summary:
        lines.append(f"Result: {_clip(te.result_summary, MAX_RESULT)}")
    if isinstance(te.result_json, dict) and te.result_json.get("created_visualization_ids"):
        lines.append("(The chart or table this step made is shown to the user next to the answer.)")
    return "\n".join(lines)


def _instructions_text(items: Sequence[dict]) -> Tuple[str, List[dict]]:
    parts, versions, used, left = [], [], 0, 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("id"):
            versions.append({"id": item.get("id"), "version_id": item.get("version_id")})
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        line = "- " + (f"{item['title']}: " if item.get("title") else "") + _clip(text, MAX_INSTRUCTION)
        if used + len(line) > MAX_INSTRUCTIONS:
            left += 1
            continue
        parts.append(line)
        used += len(line)
    if left:
        parts.append(f"({left} more instructions not shown)")
    return "\n".join(parts), versions


async def load_evidence(db: AsyncSession, run_id: str) -> Optional[Evidence]:
    run = await db.get(AgentExecution, str(run_id))
    if run is None or not run.organization_id:
        return None
    reply = await db.get(Completion, run.completion_id) if run.completion_id else None
    if run.completion_id and reply is None:
        return None   # rewound: nobody has this answer any more
    head = await db.get(Completion, reply.parent_id) if reply is not None and reply.parent_id else None
    agent_ids = [str(a) for a in (await db.execute(
        select(execution_exposed_agents.c.agent_id).where(execution_exposed_agents.c.execution_id == str(run.id))
    )).scalars().all()]
    ev = Evidence(
        run_id=str(run.id), organization_id=str(run.organization_id), report_id=run.report_id,
        head_id=str(head.id) if head is not None else None, user_id=run.user_id, status=run.status or "",
        is_eval=bool(run.is_eval_run), agent_model=run.primary_model_id,
        harness_id=(head.harness_id if head is not None else None) or (reply.harness_id if reply is not None else None),
        agent_ids=agent_ids, request=_message(head.prompt) if head is not None else "",
        reply_id=str(reply.id) if reply is not None else None, private=bool(run.content_private),
    )

    decisions = (await db.execute(
        select(PlanDecision).where(PlanDecision.agent_execution_id == ev.run_id).order_by(PlanDecision.seq)
    )).scalars().all()
    # After answering, a run may write down what it learned. That work is not
    # part of the answer.
    after = {d.id for d in decisions if d.phase == "knowledge_harness"}
    main = [d for d in decisions if d.id not in after]
    said = [(d.final_answer or d.assistant or "").strip() for d in main if d.analysis_complete]
    answer = next((t for t in reversed(said) if t), "")
    steps = [te for te in (await db.execute(
        select(ToolExecution).where(ToolExecution.agent_execution_id == ev.run_id)
        .order_by(ToolExecution.started_at, ToolExecution.created_at)
    )).scalars().all() if te.plan_decision_id not in after and te.kind != "decision"]
    ev.step_ids = [str(te.id) for te in steps]
    ev.outcomes = [te.outcome for te in steps]
    ev.has_answer = bool(answer or steps)

    snapshot = (await db.execute(
        select(ContextSnapshot).where(ContextSnapshot.agent_execution_id == ev.run_id)
        .order_by(ContextSnapshot.created_at.desc()).limit(1)
    )).scalars().first()
    view = snapshot.context_view_json if snapshot is not None and isinstance(snapshot.context_view_json, dict) else {}
    instructions, ev.instruction_versions = _instructions_text(view.get("instructions_usage") or [])
    tables = [t.get("name") for ds in ((view.get("schemas_usage") or {}).get("data_sources") or [])
              if isinstance(ds, dict) for t in ds.get("tables_used") or [] if isinstance(t, dict) and t.get("name")]

    earlier, steering = [], []
    if run.report_id and head is not None:
        before = (await db.execute(
            select(Completion).where(Completion.report_id == run.report_id, Completion.created_at < head.created_at,
                                     Completion.message_type != "steering")
            .order_by(Completion.created_at.desc()).limit(MAX_EARLIER)
        )).scalars().all()
        ids = [c.id for c in before if c.role != "user"]
        answers: Dict[str, str] = {}
        if ids:
            for cid, final, text in (await db.execute(
                select(AgentExecution.completion_id, PlanDecision.final_answer, PlanDecision.assistant)
                .join(PlanDecision, PlanDecision.agent_execution_id == AgentExecution.id)
                .where(AgentExecution.organization_id == ev.organization_id, AgentExecution.completion_id.in_(ids),
                       PlanDecision.analysis_complete.is_(True), PlanDecision.phase.is_(None))
                .order_by(PlanDecision.seq)
            )).all():
                if (final or text or "").strip():
                    answers[str(cid)] = (final or text).strip()
        for c in reversed(before):
            text = _message(c.prompt) if c.role == "user" else answers.get(str(c.id), "")
            if text:
                earlier.append(f"{'User' if c.role == 'user' else 'Assistant'}: {_clip(text, MAX_EARLIER_CHARS)}")
        steering = [_message(c.prompt) for c in (await db.execute(
            select(Completion).where(Completion.report_id == run.report_id, Completion.message_type == "steering",
                                     Completion.created_at >= head.created_at,
                                     Completion.created_at <= (run.completed_at or datetime.utcnow()))
            .order_by(Completion.created_at))).scalars().all()]
        # A scheduled prompt repeats itself; it says nothing about the last answer.
        if not head.scheduled_prompt_id:
            ev.previous_run_id = (await db.execute(
                select(AgentExecution.id)
                # A rewound answer is not the one this message follows.
                .join(Completion, Completion.id == AgentExecution.completion_id).where(
                    Completion.deleted_at.is_(None),
                    AgentExecution.organization_id == ev.organization_id, AgentExecution.report_id == run.report_id,
                    AgentExecution.created_at < run.created_at, AgentExecution.is_eval_run.is_(False),
                    AgentExecution.parent_agent_execution_id.is_(None))
                .order_by(AgentExecution.created_at.desc()).limit(1)
            )).scalar()

    asked_at = run.started_at or run.created_at or datetime.utcnow()
    parts = [f"# Request ({asked_at:%A, %Y-%m-%d})", _clip(ev.request, MAX_REQUEST) or "(empty)"]
    parts += [f"Added by the user while the assistant was working: {_clip(t, MAX_EARLIER_CHARS)}" for t in steering if t]
    if earlier:
        parts += ["", "# Earlier messages", *earlier]
    parts += ["", "# Instructions the assistant had", pii_context(instructions) or "None."]
    if tables:
        parts += ["", "# Tables the assistant could see", pii_context(_clip(", ".join(dict.fromkeys(tables)), 2000))]
    parts += ["", "# Steps it took"]
    numbered = list(enumerate(steps, 1))
    if len(numbered) > MAX_STEPS:   # the first few show the approach, the last ones the answer's basis
        keep = numbered[:5] + numbered[-(MAX_STEPS - 5):]
        parts.append(f"({len(numbered)} steps; {len(numbered) - len(keep)} in the middle not shown)")
        numbered = keep
    parts += [_step_text(n, te) for n, te in numbered] or ["None."]
    parts += ["", "# Final answer", _clip(answer, MAX_ANSWER) or "(No text. What the user got is in the steps.)"]
    ev.state = "\n".join(parts)
    return ev


# ── models ───────────────────────────────────────────────────────────────

def _value(settings: Any, key: str, default: Any = None) -> Any:
    try:
        feature = settings.get_config(key)
    except Exception:
        return default
    value = getattr(feature, "value", feature)
    return default if value is None else value


def judge_enabled(settings: Any) -> bool:
    return bool(_value(settings, SETTING_ENABLED, False))


def recheck_percent(settings: Any) -> float:
    try:
        return max(0.0, min(100.0, float(_value(settings, SETTING_RECHECK, DEFAULT_RECHECK_PERCENT))))
    except (TypeError, ValueError):
        return float(DEFAULT_RECHECK_PERCENT)


async def load_judge_model(db: AsyncSession, organization_id: str, model_id: Any, *, chat_only: bool = False):
    """An enabled model of this organization that can judge, or None."""
    from app.models.llm_model import GENERAL_CHAT_EXCLUDED_KINDS, LLMModel
    from app.models.llm_provider import LLMProvider
    if not isinstance(model_id, str) or not model_id:
        return None
    model = (await db.execute(
        select(LLMModel).join(LLMModel.provider).where(
            LLMModel.id == model_id, LLMModel.organization_id == str(organization_id), LLMModel.deleted_at.is_(None),
            LLMModel.is_enabled.is_(True), LLMProvider.deleted_at.is_(None), LLMProvider.is_enabled.is_(True),
            LLMProvider.provider_type != "bow_decision")
    )).unique().scalar_one_or_none()
    if model is None:
        return None
    if model.model_kind == "decision":
        return None if chat_only else model
    if model.model_kind in GENERAL_CHAT_EXCLUDED_KINDS or model.supports_image_generation:
        return None
    return model


async def resolve_models(db: AsyncSession, organization: Any, settings: Any, user: Any) -> Models:
    """Which models judge. What the admin chose; else the default decision
    model for the first look and the small default model for the second. The
    main default model is never used unless the admin picked it: judging every
    answer must not be billed to it silently."""
    from app.ai.model_router import default_decision_model_id, user_may_use_model
    from app.services.llm_service import LLMService

    async def usable(model):
        # The judge reads the person's request, so it is held to the same
        # access rule as any model they chat with.
        if model is None or (user is not None and not await user_may_use_model(db, organization, user, model)):
            return None
        return model

    org_id = str(organization.id)
    small = await LLMService().get_default_model(db, organization, user, is_small=True)
    small = small if judge_model_allowed(small) else None
    second = await usable(await load_judge_model(db, org_id, _value(settings, SETTING_SECOND), chat_only=True)) or small
    first = (await usable(await load_judge_model(db, org_id, _value(settings, SETTING_FIRST)))
             or await usable(await load_judge_model(db, org_id, default_decision_model_id(settings)))
             or small or second)
    return Models(first=first, second=second)


async def model_choices(db: AsyncSession, organization: Any):
    """For the settings page: what judges when nothing is chosen, and what
    can be chosen."""
    from app.models.llm_model import LLMModel
    from app.schemas.judge_schema import JudgeModel, JudgeModels

    def shown(model):
        return JudgeModel(id=str(model.id), name=model.name or model.model_id,
                          provider=getattr(model.provider, "name", None),
                          kind="decision" if model.model_kind == "decision" else "chat") if model else None

    class Unset:
        """The organization's settings with the judge's models left automatic."""
        def __init__(self, base):
            self._base = base

        def get_config(self, key, default=None):
            return None if key in (SETTING_FIRST, SETTING_SECOND) else self._base.get_config(key, default)

    automatic = await resolve_models(db, organization, Unset(await organization.get_settings(db)), None)
    ids = (await db.execute(select(LLMModel.id).where(
        LLMModel.organization_id == str(organization.id), LLMModel.deleted_at.is_(None),
        LLMModel.is_enabled.is_(True)))).scalars().all()
    usable = [m for m in [await load_judge_model(db, str(organization.id), str(i)) for i in ids] if m is not None]
    usable.sort(key=lambda m: (m.model_kind != "decision", (m.name or "").lower()))
    options = [shown(m) for m in usable]
    return JudgeModels(automatic_first=shown(automatic.first), automatic_second=shown(automatic.second),
                       first=options, second=[o for o in options if o.kind == "chat"])


async def custom_questions(db: AsyncSession, organization_id: str, harness_id: Optional[str]) -> List[C.CustomQuestion]:
    rows = (await db.execute(
        select(JudgeQuestion).where(JudgeQuestion.organization_id == str(organization_id),
                                    JudgeQuestion.deleted_at.is_(None))
        .order_by(JudgeQuestion.position, JudgeQuestion.created_at)
    )).scalars().all()
    rows = [r for r in rows if r.harness_id is None or str(r.harness_id) == str(harness_id or "")]
    rows.sort(key=lambda r: r.harness_id is not None)
    return [C.CustomQuestion(id=str(r.id), question=r.question, yes_when=r.yes_when or "",
                             source="harness" if r.harness_id else "organization") for r in rows]


# ── asking ───────────────────────────────────────────────────────────────

def _usage(ev: Evidence) -> dict:
    return {"organization_id": ev.organization_id, "user_id": ev.user_id, "report_id": ev.report_id,
            "data_source_ids": ev.agent_ids, "agent_execution_id": ev.run_id}


async def _ask(ev: Evidence, model: Any, call: Callable[[Any], Awaitable[Any]], session_maker) -> Any:
    """Run one model call billed to this run."""
    from app.ai.llm import LLM
    from app.ai.llm.usage_attribution import reset_usage_attribution, set_usage_attribution
    token = set_usage_attribution(_usage(ev))
    try:
        return await call(LLM(model, reasoning_effort="off", usage_session_maker=session_maker))
    finally:
        reset_usage_attribution(token)


async def first_look(ev: Evidence, model: Any, fallback: Any, custom: Sequence[C.CustomQuestion],
                     session_maker) -> Tuple[Optional[C.FirstLook], Any]:
    """(what the first look found, the model that answered); (None, model)
    when no model gave a usable reply."""
    asked = C.questions(custom, has_previous=ev.previous_run_id is not None)

    async def decide(llm):
        from app.ai.llm.decisions import decision_settings
        conf = decision_settings(llm.model)
        types = conf["question_types"]
        sent = [q if q["type"] in types else C.as_choice(q) for q in asked]
        size = max(1, int(conf["max_questions"]))
        batches = [sent[i:i + size] for i in range(0, len(sent), size)]
        results = await asyncio.gather(*[
            llm.decide(ev.state, b, usage_scope=SCOPE_FIRST, usage_scope_ref_id=ev.run_id,
                       timeout_ms=max(DECISION_TIMEOUT_MS, int(conf["timeout_ms"])), max_attempts=3)
            for b in batches])
        probs: Dict[str, Dict[str, float]] = {}
        for batch, result in zip(batches, results, strict=True):
            probs.update(C.parse_decision(result.by_name(), batch))
        return probs

    async def chat(llm):
        reply = await llm.ainference(C.chat_prompt(ev.state, asked), system=C.FIRST_SYSTEM, usage_scope=SCOPE_FIRST,
                                     usage_scope_ref_id=ev.run_id)
        return C.parse_chat(reply, asked)

    tried = []
    for candidate in (model, fallback):
        if candidate is None or any(candidate.id == t.id for t in tried):
            continue
        tried.append(candidate)
        decision = getattr(candidate, "model_kind", "chat") == "decision"
        for _ in range(1 if decision else 2):   # a chat model sometimes returns broken JSON
            try:
                probs = await _ask(ev, candidate, decide if decision else chat, session_maker)
            except Exception as e:
                logger.warning("judge: %s failed on run %s: %s", candidate.model_id, ev.run_id, e)
                break
            # Without the main question there is no verdict to store.
            if probs.get("completed"):
                return C.read_first(probs, custom), candidate
    return None, model


async def second_look(ev: Evidence, model: Any, flags: Sequence[C.Flag], signs: Sequence[str], settings: Any,
                      session_maker, extra: str = "") -> Optional[List[C.Verdict]]:
    from app.ai.prompt_language import _LOCALE_NAMES, resolve_locale
    state = ev.state + extra
    language = _LOCALE_NAMES.get(resolve_locale(settings), "English")
    prompt = C.second_prompt(state, flags, signs, language)

    async def chat(llm):
        return await llm.ainference(prompt, system=C.SECOND_SYSTEM, usage_scope=SCOPE_SECOND, usage_scope_ref_id=ev.run_id)

    for _ in range(2):
        try:
            verdicts = C.read_second(await _ask(ev, model, chat, session_maker), flags, state, len(ev.step_ids))
        except Exception as e:
            logger.warning("judge: second look failed on run %s: %s", ev.run_id, e)
            return None
        if verdicts is not None:
            return verdicts
    return None


# ── storing ──────────────────────────────────────────────────────────────

async def _write(session_maker, work: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
    """One short transaction in its own session, retried while SQLite is
    locked by another writer."""
    for attempt in range(5):
        try:
            async with session_maker() as db:
                out = await work(db)
                await db.commit()
                return out
        except Exception as e:
            if "database is locked" not in str(e).lower() or attempt == 4:
                raise
            await asyncio.sleep(2 ** attempt / 2)


async def _judgement(db: AsyncSession, organization_id: str, run_id: str, *, lock: bool = False) -> Optional[RunJudgement]:
    """``lock``: hold the row while it is changed. A run's own second look and
    a reaction from the next message can land at the same time."""
    stmt = select(RunJudgement).where(RunJudgement.organization_id == organization_id,
                                      RunJudgement.agent_execution_id == run_id)
    return (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()


async def _checks(db: AsyncSession, organization_id: str, run_id: str) -> List[RunJudgeCheck]:
    return list((await db.execute(
        select(RunJudgeCheck).where(RunJudgeCheck.organization_id == organization_id,
                                    RunJudgeCheck.agent_execution_id == run_id)
    )).scalars().all())


async def _finish(session_maker, run_id: str) -> None:
    """Copy the result to the columns lists and filters read."""
    from app.services.diagnosis.rollup import refresh_rollup

    async def go(db):
        await refresh_rollup(db, run_id, commit=False)
    await _write(session_maker, go)


def _row(ev: Evidence, r: C.Result) -> RunJudgeCheck:
    return RunJudgeCheck(
        organization_id=ev.organization_id, agent_execution_id=ev.run_id, check_key=r.key, source=r.source,
        question=r.question, answer=r.answer, probability=round(r.probability, 4),
        probabilities={k: round(v, 4) for k, v in r.probabilities.items()}, issue=r.issue,
        found_by="first" if r.issue else None)


async def _store_answer(db: AsyncSession, ev: Evidence, row: RunJudgement) -> None:
    """The run's outcome, the quality trend and the training data read the
    verdict from the question's own row."""
    if not ev.head_id:
        return
    response = {"score": row.quality, "reasoning": ""}
    if row.answered:
        response["answered"] = row.answered
    await db.execute(update(Completion).where(Completion.id == ev.head_id).values(
        response_score=row.quality, judge_json={"version": C.JUDGE_VERSION, "response": response}))


async def _store_first(session_maker, ev: Evidence, *, status: str, reason: Optional[str] = None,
                       look: Optional[C.FirstLook] = None, model: Any = None, signals: Sequence[str] = (),
                       sampled: bool = False) -> None:
    async def go(db: AsyncSession):
        row = await _judgement(db, ev.organization_id, ev.run_id)
        if row is None:
            row = RunJudgement(organization_id=ev.organization_id, agent_execution_id=ev.run_id)
            db.add(row)
        row.report_id, row.status, row.reason, row.version = ev.report_id, status, reason, C.JUDGE_VERSION
        row.first_model = getattr(model, "model_id", None)
        row.first_model_kind = ("decision" if getattr(model, "model_kind", "chat") == "decision" else "chat") if model else None
        row.agent_model, row.harness_id = ev.agent_model, ev.harness_id
        row.instruction_versions = ev.instruction_versions or None
        row.signals, row.sampled = list(signals) or None, sampled
        if look is None:
            return
        row.answered, row.quality = look.answered, look.quality
        await db.execute(delete(RunJudgeCheck).where(
            RunJudgeCheck.organization_id == ev.organization_id, RunJudgeCheck.agent_execution_id == ev.run_id))
        db.add_all([_row(ev, r) for r in look.results])
        await _store_answer(db, ev, row)
    await _write(session_maker, go)
    await _finish(session_maker, ev.run_id)


async def _check_twice(session_maker, ev: Evidence, models: Models, settings: Any, extra: str = "") -> None:
    """The second look, when this run has a problem or sign it has not seen."""
    if models.second is None:
        return
    async with session_maker() as db:
        row = await _judgement(db, ev.organization_id, ev.run_id)
        if row is None:
            return
        seen = set(row.second_seen or [])
        flags = [C.flag_for(c.check_key, c.answer or "", c.question)
                 for c in await _checks(db, ev.organization_id, ev.run_id)
                 if c.issue and c.verdict is None and c.check_key not in seen]
        signs = [s for s in row.signals or [] if s not in seen]
    if not flags and not signs:
        return
    verdicts = await second_look(ev, models.second, flags, signs, settings, session_maker, extra)
    if verdicts is None:
        return

    async def go(db: AsyncSession):
        row = await _judgement(db, ev.organization_id, ev.run_id, lock=True)
        stored = {c.check_key: c for c in await _checks(db, ev.organization_id, ev.run_id)}
        for v in verdicts:
            c = stored.get(v.key)
            if v.new and c is not None and c.issue:
                continue          # already judged
            if c is None:
                c = stored[v.key] = RunJudgeCheck(organization_id=ev.organization_id, agent_execution_id=ev.run_id,
                                                  check_key=v.key, source="builtin")
                db.add(c)
            if v.new:
                # The first look's answer said this was fine.
                c.issue, c.found_by = C.ISSUE_OF[v.key], "second"
                c.answer, c.probability = C.BAD_ANSWER[v.key], None
            c.verdict, c.why, c.quote, c.cause, c.suggested_fix = v.verdict, v.why, v.quote, v.cause, v.fix
            c.tool_execution_id = ev.step_ids[v.step - 1] if v.step else None
            if v.key == "completed" and v.verdict != C.VERDICT_UNSURE and (v.new or v.verdict == C.VERDICT_REJECTED):
                row.answered = C.PARTIAL if v.new else C.ANSWERED
                await _store_answer(db, ev, row)
        row.second_model, row.second_at = models.second.model_id, datetime.utcnow()
        row.second_seen = sorted(set(row.second_seen or []) | {f.key for f in flags} | set(signs))
        row.status = C.status_of((c.issue, c.verdict) for c in stored.values())
        return [c.check_key for c in stored.values()
                if c.verdict == C.VERDICT_CONFIRMED and c.check_key in {v.key for v in verdicts}]
    confirmed = await _write(session_maker, go)
    await _finish(session_maker, ev.run_id)
    if confirmed and not ev.is_eval:
        from app.services.review_producers import emit_answer_problems
        async with session_maker() as db:
            await emit_answer_problems(db, ev.run_id, confirmed)


# ── reading results ──────────────────────────────────────────────────────

async def judgements_for_trace(db: AsyncSession, organization_id: str, run_ids: Sequence[str], *, withheld=(),
                               decision_detail: bool = False) -> Dict[str, dict]:
    """What the trace shows of each run's judgement. A run withheld from this
    reader keeps its status and the names of its problems; the texts quote the
    conversation. An organization's own questions are shown to the people who
    write them (app/core/decision_visibility.py)."""
    ids = [str(i) for i in run_ids]
    if not ids:
        return {}
    org = str(organization_id)
    out: Dict[str, dict] = {}
    for j in (await db.execute(select(RunJudgement).where(
            RunJudgement.organization_id == org, RunJudgement.agent_execution_id.in_(ids)))).scalars().all():
        closed = str(j.agent_execution_id) in withheld
        out[str(j.agent_execution_id)] = {
            "status": j.status, "reason": j.reason, "version": j.version, "answered": j.answered,
            "quality": j.quality, "reaction": j.reaction, "signals": j.signals or [], "sampled": bool(j.sampled),
            "double_checked": j.second_at is not None, "checks": [], "withheld": closed,
            "first_model": j.first_model if decision_detail else None,
            "second_model": j.second_model if decision_detail else None,
        }
    order = {k: i for i, k in enumerate((*C.BUILTIN, C.REACTION_KEY))}
    rows = (await db.execute(select(RunJudgeCheck).where(
        RunJudgeCheck.organization_id == org, RunJudgeCheck.agent_execution_id.in_(list(out))))).scalars().all()
    for c in sorted(rows, key=lambda c: (order.get(c.check_key, len(order)), c.created_at, c.check_key)):
        judged = out[str(c.agent_execution_id)]
        if judged["withheld"] and not c.issue:
            continue
        mine = c.source == "builtin" or decision_detail
        item = {"key": c.check_key if mine else "custom", "source": c.source, "issue": c.issue, "verdict": c.verdict,
                "found_by": c.found_by}
        # The explanation of an organization's own question gives the question away.
        if not judged["withheld"] and mine:
            item |= {"answer": c.answer, "probability": c.probability, "question": c.question, "why": c.why, "quote": c.quote, "cause": c.cause,
                     "suggested_fix": c.suggested_fix, "tool_execution_id": c.tool_execution_id}
        judged["checks"].append(item)
    return out


# ── entry points ─────────────────────────────────────────────────────────

async def _context(db: AsyncSession, ev: Evidence):
    """(organization, settings as this run saw them, user)."""
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.harness_service import harness_service
    organization = await db.get(Organization, ev.organization_id)
    report = (await db.execute(
        select(Report).options(selectinload(Report.data_sources)).where(Report.id == ev.report_id)
    )).scalars().first() if ev.report_id else None
    settings = await harness_service.settings_for(
        db, organization, await organization.get_settings(db), ev.harness_id, report=report)
    return organization, settings, (await db.get(User, ev.user_id) if ev.user_id else None)


async def judge_run(run_id: str, session_maker) -> None:
    """Judge a run that just finished, and what its request says about the
    answer before it."""
    try:
        async with session_maker() as db:
            ev = await load_evidence(db, run_id)
            if ev is None:
                return
            organization, settings, user = await _context(db, ev)
            if not judge_enabled(settings):
                return
            models = await resolve_models(db, organization, settings, user)
            custom = await custom_questions(db, ev.organization_id, ev.harness_id)

        reason = None
        if ev.status in ("sigkill", "stopped"):
            reason = C.REASON_STOPPED
        elif ev.status not in ("success", "completed"):
            reason = C.REASON_RUN_FAILED
        elif not ev.has_answer:
            reason = C.REASON_NO_ANSWER
        elif models.first is None:
            reason = C.REASON_NO_MODEL
        if reason:
            await _store_first(session_maker, ev, status=C.NOT_SCORED, reason=reason)
            return
        look, model = await first_look(ev, models.first, models.second, custom, session_maker)
        if look is None:
            await _store_first(session_maker, ev, status=C.NOT_SCORED, reason=C.REASON_JUDGE_FAILED, model=model)
            return
        signs = C.signals(ev.outcomes, look.quality)
        problems = [(r.issue, None) for r in look.results if r.issue]
        sampled = not problems and not signs and random.random() * 100 < recheck_percent(settings)
        if sampled:
            signs = [C.SIGNAL_SAMPLE]
        await _store_first(session_maker, ev, status=C.status_of(problems), look=look, model=model, signals=signs,
                           sampled=sampled)
        # Given before there was a result to add it to (judge_thumbs_down found none).
        async with session_maker() as db:
            disliked = await _thumbs_down(db, [ev.reply_id, ev.head_id])
        if disliked is not None:
            await _add_sign(session_maker, ev, C.SIGNAL_THUMBS_DOWN)
        reaction = look.reaction
        await asyncio.gather(
            _check_twice(session_maker, ev, models, settings, _wrote(disliked)),
            _react(session_maker, ev, models, settings, reaction) if reaction is not None and ev.previous_run_id
            else asyncio.sleep(0),
        )
    except Exception:
        logger.warning("judge: run %s was not judged", run_id, exc_info=True)


async def _react(session_maker, ev: Evidence, models: Models, settings: Any, reaction: C.Result) -> None:
    """Store what this request says about the previous answer, on that answer."""
    previous = None
    for wait in PREVIOUS_WAIT:
        await asyncio.sleep(wait)
        async with session_maker() as db:
            previous = await _judgement(db, ev.organization_id, str(ev.previous_run_id))
            scored = previous is not None and previous.status != C.NOT_SCORED
            before = await load_evidence(db, str(ev.previous_run_id)) if scored else None
        if previous is not None:
            break
    if before is None:
        return   # a run nobody judged (the judge was off, or it failed) has no answer to react to

    async def go(db: AsyncSession):
        row = await _judgement(db, ev.organization_id, before.run_id, lock=True)
        row.reaction = reaction.answer
        await db.execute(delete(RunJudgeCheck).where(
            RunJudgeCheck.organization_id == ev.organization_id, RunJudgeCheck.agent_execution_id == before.run_id,
            RunJudgeCheck.check_key == C.REACTION_KEY))
        db.add(_row(before, reaction))
        if reaction.answer == "frustrated":
            row.signals = list(dict.fromkeys([*(row.signals or []), C.SIGNAL_FRUSTRATED]))
        await db.flush()
        row.status = C.status_of((c.issue, c.verdict) for c in await _checks(db, ev.organization_id, before.run_id))
    await _write(session_maker, go)
    await _finish(session_maker, before.run_id)
    if ev.private and not before.private:
        return   # a second look would quote this request where more people can read it
    if reaction.answer in ("corrects", "frustrated"):
        await _check_twice(session_maker, before, models, settings,
                           extra=f"\n\n# The user's next message\n{_clip(ev.request, MAX_REQUEST)}")


async def _thumbs_down(db: AsyncSession, completion_ids: Sequence[Optional[str]]) -> Optional[str]:
    """What the user wrote with a thumbs down ("" for nothing); None without one."""
    row = (await db.execute(
        select(CompletionFeedback.message).where(
            CompletionFeedback.completion_id.in_([str(c) for c in completion_ids if c]),
            CompletionFeedback.direction == -1)
        .order_by(CompletionFeedback.updated_at.desc()).limit(1))).first()
    return None if row is None else row.message or ""


def _wrote(message: Optional[str]) -> str:
    return f"\n\n# What the user wrote with the thumbs down\n{_clip(message, 1000)}" if message else ""


async def _add_sign(session_maker, ev: Evidence, sign: str) -> None:
    async def go(db: AsyncSession):
        row = await _judgement(db, ev.organization_id, ev.run_id, lock=True)
        row.signals = list(dict.fromkeys([*(row.signals or []), sign]))
    await _write(session_maker, go)


async def judge_thumbs_down(completion_id: str, session_maker) -> None:
    """A thumbs down sends an answer the judge passed to the second look."""
    try:
        from app.services.diagnosis.rollup import agent_execution_ids_for_completion
        async with session_maker() as db:
            for run_id in await agent_execution_ids_for_completion(db, completion_id):
                ev = await load_evidence(db, run_id)
                row = await _judgement(db, ev.organization_id, run_id) if ev is not None else None
                if row is not None and row.status != C.NOT_SCORED:
                    break
            else:
                return
            organization, settings, user = await _context(db, ev)
            if not judge_enabled(settings):
                return
            models = await resolve_models(db, organization, settings, user)
            disliked = await _thumbs_down(db, [completion_id])
        await _add_sign(session_maker, ev, C.SIGNAL_THUMBS_DOWN)
        await _check_twice(session_maker, ev, models, settings, _wrote(disliked))
    except Exception:
        logger.warning("judge: thumbs down on %s was not looked at", completion_id, exc_info=True)


def start(run_id: str, session_maker) -> None:
    """Judge in the background; the conversation never waits for it."""
    spawn(judge_run(str(run_id), session_maker))


def start_thumbs_down(completion_id: str) -> None:
    from app.dependencies import async_session_maker
    spawn(judge_thumbs_down(str(completion_id), async_session_maker))
