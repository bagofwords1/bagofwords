from typing import Optional, List, Tuple, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from fastapi import HTTPException
from datetime import datetime, timezone
import asyncio
import logging
import uuid


# --- Durable run-finished wake dispatch ---------------------------------------
# The wake that resumes the origin chat when an agent-started eval run finishes
# is dispatched as a one-shot APScheduler job (same durable pattern as
# WaitService.run_wait_wake), NOT an in-process asyncio task. The shared
# jobstore IS the queue: a worker that dies before the job runs recovers it on
# restart via misfire_grace_time — no lost wakes, and no recurring poll.
_EVAL_WAKE_PREFIX = "eval_wake:"


def _eval_wake_job_id(run_id: str) -> str:
    # Deterministic per run: replace_existing collapses duplicate schedules
    # (finalizer + streamer both observing the same finalize) into one job.
    return f"{_EVAL_WAKE_PREFIX}{run_id}"


async def run_eval_wake(job_id: str, run_id: str) -> None:
    """APScheduler callback: deliver the run-finished wake for ``run_id``.

    Every worker runs its own scheduler against the shared jobstore, so this
    may fire on more than one — the cross-worker claim lets exactly one
    proceed. Idempotency across separate fires (e.g. a misfire re-run after a
    crash) is handled by ``wake_on_finish``: it is cleared only after the wake
    completion is created, so a crash mid-delivery re-fires (at-least-once,
    absorbed by the 'already handled, acknowledge and stop' wake guidance)
    rather than dropping the notification.
    """
    from app.core.scheduler import claim_scheduled_run
    if not await asyncio.to_thread(claim_scheduled_run, job_id):
        return
    await TestRunService()._fire_eval_wake(run_id)


def _agent_metadata_from_execution(ae) -> Dict[str, Any]:
    """Extract eval-visible metadata from an AgentExecution row.

    Pulls durations directly and token counts from token_usage_json when
    present. Counts plan decisions via the lazy ``plan_decisions``
    relationship for total_iterations.
    """
    if ae is None:
        return {}
    usage = getattr(ae, "token_usage_json", None) or {}
    if not isinstance(usage, dict):
        usage = {}

    def _pick(*keys):
        for k in keys:
            v = usage.get(k)
            if isinstance(v, (int, float)):
                return v
        return None

    return {
        "total_duration_ms": getattr(ae, "total_duration_ms", None),
        "first_token_ms": getattr(ae, "first_token_ms", None),
        "thinking_ms": getattr(ae, "thinking_ms", None),
        "input_tokens": _pick("input_tokens", "prompt_tokens"),
        "output_tokens": _pick("output_tokens", "completion_tokens"),
        "total_tokens": _pick("total_tokens"),
    }

from app.models.eval import TestSuite, TestCase, TestRun, TestResult
from app.core.eval_scope import agent_scope_clause
from app.models.report import Report
from app.models.completion import Completion
from app.services.completion_service import CompletionService
from app.schemas.completion_v2_schema import CompletionCreate, PromptSchema
from app.schemas.test_dashboard_schema import TestMetricsSchema, TestSuiteSummarySchema
from app.streaming.completion_stream import CompletionEventQueue
from app.settings.database import create_async_session_factory
from app.ai.agent_v2 import AgentV2
from app.models.agent_execution import AgentExecution
from app.services.test_evaluation_service import TestEvaluationService
from app.ai.agents.judge.judge import Judge, eval_judge_model_allowed
from app.models.organization import Organization
from app.errors import AppError, ErrorCode


# Terminal states, shared by the background finalizer and the SSE streamer.
RESULT_TERMINAL_STATUSES = {"pass", "fail", "error", "stopped"}
RUN_TERMINAL_STATUSES = {"success", "error", "stopped"}

# Default org-level cap on simultaneously executing eval runs. Overridable
# per org via OrganizationSettings.config['max_concurrent_eval_runs'].
DEFAULT_MAX_CONCURRENT_EVAL_RUNS = 3

# How long the background finalizer waits for a single case's agent turns
# before marking the result as errored (seconds).
CASE_WATCH_TIMEOUT_S = 15 * 60


# A run still in progress this long after it started has lost its watcher (the
# watcher lives in the process that started the run): every case is given up on
# at CASE_WATCH_TIMEOUT_S, the rest is slack for grading.
STALE_RUN_AFTER_S = 2 * CASE_WATCH_TIMEOUT_S


def summarize_statuses(statuses) -> Dict[str, int]:
    """Case counts of a run (its ``summary_json``). ``errors`` are cases that
    gave no verdict (provider failure, crash, stop, timeout); ``failed`` are the
    ones whose expectations were not met."""
    statuses = list(statuses)
    return {
        "total": len(statuses),
        "passed": sum(1 for s in statuses if s == "pass"),
        "failed": sum(1 for s in statuses if s == "fail"),
        "errors": sum(1 for s in statuses if s == "error"),
    }


async def sweep_stale_eval_runs() -> int:
    """Scheduled job: close runs left in progress by a worker that died."""
    return await TestRunService().close_stale_runs()


class TestRunService:
    def __init__(self) -> None:
        self.completions = CompletionService()
        self.evaluator = TestEvaluationService()

    # -------- Helpers --------

    async def _attach_case_names(self, db: AsyncSession, results: List[TestResult]) -> None:
        """Set the transient ``case_name`` serialized by TestResultSchema.

        Not filtered on ``deleted_at``: deleting a case keeps its row, and the
        runs it was part of still have to name it.
        """
        case_ids = {str(r.case_id) for r in results}
        if not case_ids:
            return
        rows = await db.execute(select(TestCase.id, TestCase.name).where(TestCase.id.in_(case_ids)))
        names = {str(case_id): name for case_id, name in rows.all()}
        for r in results:
            r.case_name = names.get(str(r.case_id))

    async def _save_run_summary(self, db: AsyncSession, run: TestRun, results: List[TestResult]) -> None:
        """Save summary_json with the case counts when a test run completes."""
        run.summary_json = summarize_statuses(r.status for r in results)
        db.add(run)
        await db.commit()
    
    async def _resolve_cases_inputs(self, db: AsyncSession, organization_id: str, case_ids: Optional[List[str]], suite_id: Optional[str]) -> List[TestCase]:
        if case_ids and len(case_ids) > 0:
            res = await db.execute(
                select(TestCase)
                .where(TestCase.id.in_([str(c) for c in case_ids]))
                .where(TestCase.deleted_at.is_(None))
            )
            cases: List[TestCase] = res.scalars().all()
            if not cases:
                raise HTTPException(status_code=400, detail="No test cases found")
            # Validate suites belong to org
            for c in cases:
                _ = await self._get_suite(db, str(organization_id), str(c.suite_id))
            return cases
        if suite_id:
            _ = await self._get_suite(db, str(organization_id), str(suite_id))
            return await self._get_cases(db, str(suite_id))
        raise HTTPException(status_code=400, detail="Provide case_ids or suite_id")

    async def _get_suite(self, db: AsyncSession, organization_id: str, suite_id: str) -> TestSuite:
        res = await db.execute(select(TestSuite).where(TestSuite.id == suite_id, TestSuite.organization_id == str(organization_id)))
        suite = res.scalar_one_or_none()
        if not suite:
            raise HTTPException(status_code=404, detail="Test suite not found")
        return suite

    async def _get_cases(
        self,
        db: AsyncSession,
        suite_id: str,
        *,
        status: Optional[str] = "active",
    ) -> List[TestCase]:
        """Fetch cases for a suite. Defaults to ``status='active'`` so
        suite-level / scheduled runs skip drafts and archived cases. Pass
        ``status=None`` to include every status (e.g. for UI listings).
        """
        stmt = select(TestCase).where(TestCase.suite_id == str(suite_id), TestCase.deleted_at.is_(None))
        if status is not None:
            stmt = stmt.where(TestCase.status == status)
        stmt = stmt.order_by(TestCase.created_at.asc())
        res = await db.execute(stmt)
        return res.scalars().all()

    async def _apply_case_fixtures(self, db: AsyncSession, organization, current_user, cases: List[TestCase]) -> None:
        """Seed declarative pre-run state the cases depend on (fixtures_json).

        Currently: published org-wide instructions. Idempotent — a live
        instruction with identical text is not re-created, so repeated runs
        (and multiple cases sharing a seed) don't accumulate duplicates.
        Must run BEFORE the run's build_id is resolved: seeding through
        InstructionService promotes a new main build (admin auto-approve),
        and the run should execute against that build.
        """
        seeds: List[Dict[str, Any]] = []
        status_by_ds: Dict[str, str] = {}
        for case in cases:
            fx = getattr(case, "fixtures_json", None) or {}
            for seed in fx.get("instructions") or []:
                text = (seed.get("text") or "").strip()
                if text and all(s["text"] != text for s in seeds):
                    seeds.append({"text": text, "category": seed.get("category") or "general"})
            agent_status = fx.get("agent_status")
            if agent_status in ("training", "development", "ok"):
                for ds_id in (case.data_source_ids_json or []):
                    status_by_ds[str(ds_id)] = agent_status

        if status_by_ds:
            from app.models.data_source import DataSource
            rows = (
                await db.execute(
                    select(DataSource).where(
                        DataSource.id.in_(list(status_by_ds.keys())),
                        DataSource.organization_id == str(organization.id),
                    )
                )
            ).scalars().all()
            changed = False
            for ds in rows:
                target = status_by_ds.get(str(ds.id))
                if target and (ds.reliability_status or "training") != target:
                    ds.reliability_status = target
                    db.add(ds)
                    changed = True
            if changed:
                await db.commit()

        if not seeds:
            return

        from app.models.instruction import Instruction
        from app.schemas.instruction_schema import InstructionCreate
        from app.services.instruction_service import InstructionService

        svc = InstructionService()
        for seed in seeds:
            existing = (
                await db.execute(
                    select(Instruction.id).where(
                        Instruction.organization_id == str(organization.id),
                        Instruction.text == seed["text"],
                        Instruction.status == "published",
                        Instruction.deleted_at.is_(None),
                    ).limit(1)
                )
            ).scalar_one_or_none()
            if existing:
                continue
            await svc.create_instruction(
                db,
                InstructionCreate(
                    text=seed["text"],
                    category=seed["category"],
                    status="published",
                ),
                current_user,
                organization,
                force_global=True,
            )

    @staticmethod
    async def _live_targets(db: AsyncSession, organization_id: str, ds_ids: List[str]) -> List[Any]:
        """The agents a case is pinned to; 409 when one of them can't be used."""
        from app.models.data_source import DataSource
        from sqlalchemy.orm import lazyload
        requested = set(ds_ids)
        agents = list(await db.scalars(select(DataSource).options(lazyload("*")).where(
            DataSource.organization_id == organization_id, DataSource.id.in_(requested),
            DataSource.deleted_at.is_(None), DataSource.is_active.is_(True),
            DataSource.publish_status != "disabled",
        )))
        if {agent.id for agent in agents} != requested:
            raise HTTPException(409, "An eval target is unavailable")
        return agents

    async def _head_model(self, db: AsyncSession, organization, current_user, model_id: Optional[str]):
        """The model a case's head completion records: its own, else the default."""
        model = None
        if model_id:
            try:
                model = await self.completions.llm_service.get_model_by_id(db, organization, current_user, model_id)
            except Exception:
                model = None
        if not model:
            model = await self.completions.llm_service.get_default_model_for_user(db, organization, current_user)
        if not model:
            raise HTTPException(status_code=400, detail="No default LLM model configured. Please configure a default model in organization settings.")
        return model

    async def _check_startable(self, db: AsyncSession, organization, current_user, cases: List[TestCase], *, check_models: bool = True) -> None:
        """Refuse what starting these cases would refuse, before a run exists:
        a rejected request must not leave a run behind that counts against the
        organization's concurrent-run limit."""
        for case in cases:
            targets = [str(x) for x in (case.data_source_ids_json or [])]
            if targets:
                await self._live_targets(db, str(organization.id), targets)
            if not check_models:
                continue
            turns = [case.prompt_json] + [(t or {}).get("prompt") for t in (case.additional_turns_json or [])]
            for model_id in {(turn or {}).get("model_id") for turn in turns}:
                if not model_id:
                    await self._head_model(db, organization, current_user, None)
                    continue
                model = await self.completions.llm_service.get_model_by_id(
                    db, organization, current_user, model_id, agents=set(targets))
                provider = getattr(model, "provider", None)
                if (
                    model is None or model.deleted_at or not model.is_enabled
                    or provider is None or provider.deleted_at or not provider.is_enabled
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Test case '{case.name}' uses a model that is no longer available. Choose another model for it.",
                    )

    async def _stop_case_agents(self, db: AsyncSession, results: List[TestResult], organization, current_user) -> None:
        """Stop the agents still working on these results, the way
        /api/completions/{id}/sigkill does. Best effort."""
        for r in results:
            try:
                running = (await db.execute(
                    select(Completion)
                    .where(
                        Completion.report_id == str(r.report_id),
                        Completion.parent_id == str(r.head_completion_id),
                        Completion.role == "system",
                        Completion.status == "in_progress",
                    )
                    .order_by(Completion.created_at.desc())
                )).scalars().all()
                for sc in running:
                    try:
                        await self.completions.update_completion_sigkill(
                            db, str(sc.id), current_user, organization, authorize=False
                        )
                    except Exception:
                        pass
            except Exception:
                pass

    async def _close_run_as_error(self, session: AsyncSession, run: TestRun, reason: str) -> None:
        """End a run nothing drives anymore: its open cases become errors."""
        results = (await session.scalars(select(TestResult).where(TestResult.run_id == str(run.id)))).all()
        for r in results:
            if r.status not in RESULT_TERMINAL_STATUSES:
                r.status = "error"
                r.failure_reason = reason
        run.status = "error" if any(r.status != "pass" for r in results) or not results else "success"
        run.finished_at = datetime.utcnow()
        await self._save_run_summary(session, run, list(results))
        if run.wake_on_finish:
            self._schedule_eval_wake(str(run.id))

    async def _abort_run(self, db: AsyncSession, run_id: str, organization_id: str, user_id: str, exc: Exception) -> None:
        """The run was saved but starting its cases raised: close it and stop
        the cases that did start. On a fresh session, as ``db`` may be broken."""
        from app.models.user import User

        try:
            await db.rollback()
            async_session = create_async_session_factory()
            async with async_session() as session:
                run = await session.get(TestRun, run_id)
                if run is None or run.status in RUN_TERMINAL_STATUSES:
                    return
                results = (await session.scalars(select(TestResult).where(TestResult.run_id == run_id))).all()
                await self._stop_case_agents(
                    session, list(results), await session.get(Organization, organization_id), await session.get(User, user_id))
                run.wake_on_finish = False  # the caller gets the error itself
                await self._close_run_as_error(session, run, f"Could not start the run: {getattr(exc, 'detail', None) or exc}")
        except Exception:
            logging.exception(f"eval run {run_id}: could not close it after a failed start")

    async def close_stale_runs(self) -> int:
        """Close runs whose worker died before finishing them."""
        from datetime import timedelta

        cutoff = datetime.utcnow() - timedelta(seconds=STALE_RUN_AFTER_S)
        async_session = create_async_session_factory()
        async with async_session() as session:
            runs = (await session.scalars(select(TestRun).where(
                TestRun.status == "in_progress",
                func.coalesce(TestRun.started_at, TestRun.created_at) < cutoff,
            ))).all()
            for run in runs:
                await self._close_run_as_error(session, run, "Interrupted: the server stopped before this case finished")
        if runs:
            logging.warning(f"closed {len(runs)} eval run(s) left in progress by a stopped worker")
        return len(runs)

    async def _create_stub_report(self, db: AsyncSession, organization_id: str, user_id: str, title: str, ds_ids: Optional[List[str]] = None, folder_id=None, pin_targets=False) -> Report:
        slug = f"testrun-{uuid.uuid4().hex[:12]}"
        report = Report(
            title=title,
            slug=slug,
            status="draft",
            report_type="test",
            eval_target_ids=list(ds_ids or []),
            agent_folder_id=folder_id,
            user_id=user_id,
            organization_id=organization_id,
        )
        agents = []
        if ds_ids and (pin_targets or not folder_id):
            agents = await self._live_targets(db, organization_id, ds_ids)
        report.data_sources = agents
        db.add(report)
        await db.flush()
        return report

    async def _create_head_completion(self, db: AsyncSession, report_id: str, organization, current_user, prompt: Dict[str, Any]) -> Completion:
        """
        Create a user head completion for a test result, aligned with CompletionService semantics:
        - Resolve model from prompt.model_id or organization default
        - Normalize prompt fields (e.g., widget_id as string or None)
        - Compute turn_index based on last completion in the report
        - Do not set 'completion' for user role
        """
        # Resolve model
        prompt_dict: Dict[str, Any] = dict(prompt or {})
        model = await self._head_model(db, organization, current_user, prompt_dict.get("model_id"))

        # Normalize widget_id
        if prompt_dict.get("widget_id"):
            try:
                prompt_dict["widget_id"] = str(prompt_dict["widget_id"])
            except Exception:
                prompt_dict["widget_id"] = None
        else:
            prompt_dict["widget_id"] = None

        # Compute turn index
        last_completion = await self.completions.get_last_completion(db, report_id)
        turn_index = last_completion.turn_index + 1 if last_completion else 0

        head = Completion(
            prompt=prompt_dict or None,
            model=model.model_id,
            widget_id=prompt_dict.get("widget_id"),
            report_id=report_id,
            turn_index=turn_index,
            message_type="table",
            role="user",
            status="success",
            user_id=str(current_user.id) if current_user else None,
        )
        db.add(head)
        await db.commit()
        await db.refresh(head)

        # Best-effort: create mentions based on prompt content
        try:
            await self.completions.mention_service.create_completion_mentions(db, head)
        except Exception:
            pass

        return head

    async def _require_org_build(self, db: AsyncSession, organization, build_id: Optional[str]) -> None:
        """A caller-supplied instruction build must belong to the organization."""
        if not build_id:
            return
        from app.models.instruction_build import InstructionBuild
        owned = await db.scalar(
            select(InstructionBuild.id).where(
                InstructionBuild.id == str(build_id),
                InstructionBuild.organization_id == str(organization.id),
            )
        )
        if owned is None:
            raise HTTPException(status_code=404, detail="Build not found")

    async def _authorize_folder_cases(self, db: AsyncSession, organization, current_user, cases: List[TestCase], folder_id: str) -> List[str]:
        """Check the user may run these cases in the folder; return the ids of
        the agents a case without pinned agents runs against."""
        from types import SimpleNamespace
        from app.services.folder_knowledge import require_capability
        from app.ai.tools.implementations.agent_focus_common import resolve_run_agents
        from app.routes.test import _require_case_authority
        from app.models.folder import folder_eval_suites

        await require_capability(db, organization, current_user, folder_id, "manage_evals")
        roster = sorted(a.id for a in await resolve_run_agents(db, organization, current_user,
                        SimpleNamespace(agent_folder_id=folder_id, data_sources=[])))
        linked = set(await db.scalars(select(folder_eval_suites.c.suite_id).where(
            folder_eval_suites.c.folder_id == folder_id)))
        if not {str(c.suite_id) for c in cases} <= linked:
            raise HTTPException(404, "Suite unavailable")
        for case in cases:
            suite = await db.get(TestSuite, case.suite_id)
            if suite.owner_folder_id:
                await require_capability(db, organization, current_user, suite.owner_folder_id, "manage_evals")
            if case.data_source_ids_json or not suite.owner_folder_id:
                await _require_case_authority(db, current_user, organization, case)
            if not set(case.data_source_ids_json or []) <= set(roster):
                raise HTTPException(409, "An eval target is unavailable in this folder")
        return roster

    async def _pick_run_folder(self, db: AsyncSession, cases: List[TestCase], scope_folder_ids: List[str]) -> str:
        """The folder a conversation's run of folder-owned cases executes in:
        the conversation's own folder when it holds every suite, or the folder
        that owns them when the conversation has none selected. Authority is
        checked separately (_authorize_folder_cases)."""
        from app.models.folder import folder_eval_suites

        blocked = [c.name for c in cases if c.status != "active"]
        if blocked:
            raise HTTPException(409, f"Only active evals can run in a folder. Promote these first: {', '.join(blocked)}")
        blocked = [c.name for c in cases if c.fixtures_json]
        if blocked:
            raise HTTPException(409, f"Evals with fixtures cannot run in a folder: {', '.join(blocked)}")
        suite_ids = {str(c.suite_id) for c in cases}
        owners = set(await db.scalars(select(TestSuite.owner_folder_id).where(
            TestSuite.id.in_(suite_ids), TestSuite.owner_folder_id.is_not(None))))
        candidates = scope_folder_ids or sorted(owners)
        links = (await db.execute(select(folder_eval_suites.c.folder_id, folder_eval_suites.c.suite_id).where(
            folder_eval_suites.c.folder_id.in_(candidates), folder_eval_suites.c.suite_id.in_(suite_ids)))).all()
        holding = [f for f in candidates if suite_ids <= {sid for fid, sid in links if fid == f}]
        if holding:
            return next((f for f in holding if f in owners), holding[0])
        if scope_folder_ids:
            raise HTTPException(409, "These evals are not in this conversation's folder. Select the folder that contains them")
        raise HTTPException(409, "These evals belong to different folders. Run each folder's evals separately")

    async def _execute_run_headless(self, run_id: str, organization_id: str, user_id: str) -> None:
        """Execute a run created by ``create_run`` with no browser attached, by
        consuming the same stream the run page opens."""
        from app.models.user import User

        async_session = create_async_session_factory()
        try:
            async with async_session() as session:
                organization = await session.get(Organization, str(organization_id))
                user = await session.get(User, str(user_id))
                response = await self.stream_run(session, organization, user, str(run_id))
                async for _ in response.body_iterator:
                    pass
        except Exception as e:
            logging.exception(f"eval run {run_id}: background execution failed: {e}")
            # Cases that never started would otherwise sit until the watch
            # timeout; the watcher armed by create_run then finalizes the run.
            async with async_session() as session:
                rows = (await session.scalars(select(TestResult).where(
                    TestResult.run_id == str(run_id), TestResult.status == "init"))).all()
                for row in rows:
                    row.status = "error"
                    row.failure_reason = f"Could not start the agent: {e}"
                await session.commit()

    async def create_run(self, db: AsyncSession, organization, current_user, case_ids: Optional[List[str]] = None, trigger_reason: Optional[str] = "manual", build_id: Optional[str] = None, folder_id: Optional[str] = None, origin_report_id: Optional[str] = None, origin_user_id: Optional[str] = None, wake_on_finish: bool = False) -> TestRun:
        await self._require_org_build(db, organization, build_id)
        # Resolve cases set
        if not case_ids or len(case_ids) == 0:
            raise HTTPException(status_code=400, detail="case_ids is required")
        res = await db.execute(select(TestCase).where(TestCase.id.in_([str(c) for c in case_ids])))
        cases: List[TestCase] = res.scalars().all()
        if not cases:
            raise HTTPException(status_code=400, detail="No test cases found")
        # Ensure all cases belong to the same organization via their suites
        # (minimal guard: just ensure suites exist in org)
        suite_ids_set = set()
        for c in cases:
            suite = await self._get_suite(db, str(organization.id), str(c.suite_id))
            if suite.owner_folder_id and not folder_id:
                raise HTTPException(409, "Select a folder to run this suite")
            if folder_id and (c.deleted_at or c.status != "active" or c.fixtures_json):
                raise HTTPException(409, "Case is unavailable for folder routing")
            suite_ids_set.add(str(c.suite_id))

        roster = []
        if folder_id:
            roster = await self._authorize_folder_cases(db, organization, current_user, cases, folder_id)
            if len(cases) != len(set(case_ids)):
                raise HTTPException(404, "Suite unavailable")

        # A pinned model that is gone falls back to the default here (as in
        # stream_run), so only the default has to exist.
        await self._check_startable(db, organization, current_user, cases, check_models=False)
        for c in cases:
            await self._head_model(db, organization, current_user, (c.prompt_json or {}).get("model_id"))

        # Build human-readable run title
        title: str
        case_names = [c.name for c in cases]
        preview = ", ".join(case_names[:2])
        remaining = max(0, len(case_names) - 2)
        title = preview + (f" +{remaining} more" if remaining > 0 else "")
        # If exactly one suite and all cases from that suite are included, you can later enhance
        # to compute "Suite Tests Run #N". For now, keep simple case-centric title.
        suite_ids_str = ",".join(sorted(suite_ids_set))

        # Seed case fixtures before resolving the build (see
        # _apply_case_fixtures — seeding can promote a new main build).
        await self._apply_case_fixtures(db, organization, current_user, cases)

        # Resolve build_id: use provided or get current main build
        resolved_build_id = build_id
        if not resolved_build_id:
            # Get main build for this organization
            from app.core.main_build import resolve_main_build_id
            resolved_build_id = await resolve_main_build_id(db, str(organization.id))

        # Create run
        run = TestRun(
            suite_ids=suite_ids_str,
            requested_by_user_id=str(current_user.id) if current_user else None,
            trigger_reason=trigger_reason or "manual",
            status="in_progress",
            started_at=datetime.utcnow(),
            title=title,
            build_id=resolved_build_id,
            origin_report_id=str(origin_report_id) if origin_report_id else None,
            origin_user_id=str(origin_user_id) if origin_user_id else None,
            wake_on_finish=bool(wake_on_finish and origin_report_id),
        )
        db.add(run)
        await db.flush()

        run_id, org_id, user_id = str(run.id), str(organization.id), str(current_user.id)
        try:
            return await self._create_run_results(db, organization, current_user, run, cases, folder_id, roster)
        except Exception as e:
            await self._abort_run(db, run_id, org_id, user_id, e)
            raise

    async def _create_run_results(
        self, db: AsyncSession, organization, current_user, run: TestRun, cases: List[TestCase],
        folder_id: Optional[str], roster: List[str],
    ) -> TestRun:
        # Create placeholder TestResult per case (with stub report + head completion)
        created_results: List[Tuple[TestResult, TestCase]] = []
        for case in cases:
            report_title = f"Test Run · {case.name}"
            use_folder_roster = folder_id and not case.data_source_ids_json
            targets = roster if use_folder_roster else list(case.data_source_ids_json or [])
            report = await self._create_stub_report(
                db, str(organization.id), str(current_user.id), report_title,
                ds_ids=targets, folder_id=folder_id, pin_targets=bool(case.data_source_ids_json),
            )
            head = await self._create_head_completion(db, str(report.id), organization, current_user, prompt=case.prompt_json or {})

            # Build initial result_json snapshot from case expectations
            try:
                spec = dict(case.expectations_json or {})
                rules = spec.get("rules") or []
                result_json = {
                    "spec": {
                        "spec_version": spec.get("spec_version") or 1,
                        "rules": rules,
                        "order_mode": spec.get("order_mode"),
                    },
                    "totals": {
                        "total": len(rules),
                        "passed": 0,
                        "failed": 0,
                        "duration_ms": None,
                    },
                    "rule_results": [],
                }
            except Exception:
                result_json = None

            result = TestResult(
                data_source_ids_json=targets,
                folder_id=folder_id,
                run_id=str(run.id),
                case_id=str(case.id),
                head_completion_id=str(head.id),
                status="init",
                report_id=str(report.id),
                result_json=result_json,
            )
            db.add(result)
            created_results.append((result, case))
        await db.commit()
        # Load the run's eager `build` relationship before it is serialized.
        # The object was built in this session, so `build` was never loaded;
        # TestRunSchema reads `build_number`, which touches it, and a lazy load
        # during response validation raises MissingGreenlet — a 500 for every
        # run started in an org that has a main build (the run itself was
        # already committed). create_run_batch refreshes the same way.
        await db.refresh(run)
        for result, _case in created_results:
            await db.refresh(result)

        # Watchdog: arm the background finalizer at creation. Execution
        # normally starts when a client opens the run page's stream, but if
        # that never happens (redirect failed, tab closed, API-created run)
        # the watcher times out and errors the results instead of leaving
        # the run in_progress forever. Idempotent with the streamer's own
        # watcher — _watch_case exits as soon as a result is terminal.
        asyncio.create_task(self._watch_and_finalize(
            run_id=str(run.id),
            organization_id=str(organization.id),
            user_id=str(current_user.id),
            watches=[
                {
                    "result_id": str(result.id),
                    "report_id": str(result.report_id),
                    "expected_turns": 1 + len(list(getattr(case, "additional_turns_json", None) or [])),
                }
                for result, case in created_results
            ],
        ))

        return run

    async def run_suite(self, db: AsyncSession, organization, current_user, suite_id: str, background: bool = True) -> TestRun:
        # Get all cases for a suite and create a run
        cases = await self._get_cases(db, suite_id)
        if not cases:
            # Suite runs take active cases only. Say so, and how many drafts
            # are waiting — "no test cases" on a folder showing ten reads as a bug.
            drafts = len(await self._get_cases(db, suite_id, status="draft"))
            raise AppError.bad_request(
                ErrorCode.TEST_SUITE_NO_ACTIVE_CASES,
                f"No active test cases in this suite ({drafts} drafts). Activate them to run the suite.",
                drafts=drafts,
            )
        return await self.create_run(db, organization, current_user, case_ids=[str(c.id) for c in cases], trigger_reason="manual")

        # The below implementation will be re-enabled once report linkage is added

    async def get_run(self, db: AsyncSession, organization_id: str, current_user, run_id: str) -> TestRun:
        res = await db.execute(select(TestRun).where(TestRun.id == run_id))
        run = res.scalar_one_or_none()
        if not run:
            raise HTTPException(status_code=404, detail="Test run not found")
        # Ensure run's suites belong to org (best-effort check)
        for sid in (run.suite_ids.split(",") if getattr(run, "suite_ids", "") else []):
            _ = await self._get_suite(db, organization_id, str(sid))
        return run

    async def list_runs(self, db: AsyncSession, organization_id: str, current_user, suite_id: Optional[str] = None, status: Optional[str] = None, page: int = 1, limit: int = 20, data_source_id: Optional[str] = None, scope: Optional[str] = None, folder_id: Optional[str] = None) -> List[TestRun]:
        # TestRun has no organization_id column — scope through the
        # results → cases → suites chain on EVERY branch. The unfiltered
        # branch used to be a bare select(TestRun), leaking other orgs' run
        # metadata to anyone with manage_evals in any org.
        stmt = (
            select(TestRun)
            .join(TestResult, TestResult.run_id == TestRun.id)
            .join(TestCase, TestCase.id == TestResult.case_id)
            .join(TestSuite, TestSuite.id == TestCase.suite_id)
            .where(TestSuite.organization_id == str(organization_id))
        )
        if folder_id:
            stmt = stmt.where(TestResult.folder_id == folder_id)
        if status:
            stmt = stmt.where(TestRun.status == status)
        if suite_id:
            await self._get_suite(db, organization_id, suite_id)
            stmt = stmt.where(TestCase.suite_id == str(suite_id))
        # Narrow to one agent's runs. The join already fans a run out over the
        # cases it executed, so a WHERE here keeps a run when ANY of its cases
        # concerns the agent — the union that run relevance calls for, since a
        # routing eval spanning A and B is genuinely part of A's history.
        #
        # Deliberately NOT filtered on TestCase.deleted_at: the case list is,
        # so a client that resolved this by intersecting with the case list lost
        # every past run of a case that was later deleted. The run happened; it
        # stays in the agent's history.
        agent_clause = agent_scope_clause(TestCase.data_source_ids_json, data_source_id, scope)
        if agent_clause is not None:
            stmt = stmt.where(agent_clause)
        # Distinct over id + created_at, not the entity: TestRun carries a
        # ``json`` summary column, and Postgres SELECT DISTINCT needs an
        # equality operator for every selected column — which the json type has
        # none of. created_at has to be selected too, because Postgres also
        # requires every ORDER BY expression to appear in a DISTINCT select
        # list; it is functionally determined by the id, so the pair is still
        # one row per run. Paginate the id list, then load the rows.
        id_stmt = (
            stmt.with_only_columns(TestRun.id, TestRun.created_at, maintain_column_froms=True)
            .order_by(TestRun.created_at.desc())
            .distinct()
            .offset((page - 1) * limit)
            .limit(limit)
        )
        ids = [row.id for row in (await db.execute(id_stmt)).all()]
        if not ids:
            return []
        res = await db.execute(
            select(TestRun)
            .where(TestRun.id.in_(ids))
            .order_by(TestRun.created_at.desc())
        )
        runs = res.scalars().all()

        # Embed per-case statuses (one batched query) so list clients don't
        # fan out a /runs/{id}/results request per run.
        if runs:
            run_ids = [str(r.id) for r in runs]
            rows = (
                await db.execute(
                    select(TestResult.run_id, TestResult.case_id, TestResult.status)
                    .where(TestResult.run_id.in_(run_ids))
                )
            ).all()
            by_run: Dict[str, List[Dict[str, str]]] = {}
            for run_id_v, case_id_v, status_v in rows:
                by_run.setdefault(str(run_id_v), []).append(
                    {"case_id": str(case_id_v), "status": str(status_v or "")}
                )
            for r in runs:
                r.case_results = by_run.get(str(r.id), [])  # transient, serialized by TestRunSchema
        return runs

    async def list_results(self, db: AsyncSession, organization_id: str, current_user, run_id: str) -> List[TestResult]:
        _ = await self.get_run(db, organization_id, current_user, run_id)
        res = await db.execute(select(TestResult).where(TestResult.run_id == str(run_id)).order_by(TestResult.created_at.asc()))
        rows = res.scalars().all()
        # Normalize empty dicts to None to satisfy response schema when result_json is not populated yet
        for r in rows:
            try:
                if isinstance(getattr(r, "result_json", None), dict) and not getattr(r, "result_json"):
                    r.result_json = None
            except Exception:
                pass
        await self._attach_case_names(db, rows)
        return rows

    async def get_result_transcript(
        self,
        db: AsyncSession,
        organization,
        current_user,
        result_id: str,
        max_messages: int = 40,
    ) -> str:
        """Render the message-context view of a TestResult's report using
        the same ``MessageContextBuilder`` the agent uses internally.

        This gives eval reports the same digests (tool summaries, row
        counts, viz ids, etc.) without duplicating the tool-specific
        logic here.
        """
        # Resolve result → report (org-scoped).
        res = await db.execute(select(TestResult).where(TestResult.id == str(result_id)))
        result = res.scalar_one_or_none()
        if not result:
            raise HTTPException(status_code=404, detail="Test result not found")
        _ = await self.get_run(db, str(organization.id), current_user, str(result.run_id))

        report = await db.get(Report, str(result.report_id))
        if not report:
            raise HTTPException(status_code=404, detail="Report for result not found")

        from app.ai.context.builders.message_context_builder import MessageContextBuilder
        # Ensure org.settings is loaded so the builder can read
        # allow_llm_see_data without triggering a lazy lookup from a
        # closed session.
        try:
            await organization.get_settings(db)
        except Exception:
            pass
        builder = MessageContextBuilder(db=db, organization=organization, report=report, user=current_user)
        return await builder.build_context(max_messages=max_messages)

    async def get_result(self, db: AsyncSession, organization_id: str, current_user, result_id: str) -> TestResult:
        res = await db.execute(select(TestResult).where(TestResult.id == result_id))
        result = res.scalar_one_or_none()
        if not result:
            raise HTTPException(status_code=404, detail="Test result not found")
        # ensure run -> suite in org
        _ = await self.get_run(db, organization_id, current_user, str(result.run_id))
        # Normalize empty dict to None for response validation
        try:
            if isinstance(getattr(result, "result_json", None), dict) and not getattr(result, "result_json"):
                result.result_json = None
        except Exception:
            pass
        await self._attach_case_names(db, [result])
        return result

    async def stop_run(self, db: AsyncSession, organization_id: str, current_user, run_id: str) -> TestRun:
        """
        Gracefully stop an in-progress run:
        - Mark run.status = 'stopped' and set finished_at
        - Mark any in-progress results as 'error' with a failure_reason
        """
        res = await db.execute(select(TestRun).where(TestRun.id == run_id))
        run = res.scalar_one_or_none()
        if not run:
            raise HTTPException(status_code=404, detail="Test run not found")
        # Ensure run's suites belong to org (best-effort guard across all suite_ids)
        for sid in (run.suite_ids.split(",") if getattr(run, "suite_ids", "") else []):
            _ = await self._get_suite(db, organization_id, str(sid))

        if getattr(run, "status", None) != "in_progress":
            return run
        
        # Fetch organization for audit logging
        organization = None
        try:
            org_result = await db.execute(
                select(Organization).where(Organization.id == organization_id)
            )
            organization = org_result.scalar_one_or_none()
        except Exception:
            pass
        
        # Send sigkill to any in-progress system completions for this run, so
        # AgentV2 cancels promptly.
        started = (await db.scalars(select(TestResult).where(TestResult.run_id == str(run.id)))).all()
        await self._stop_case_agents(db, list(started), organization, current_user)

        # Mark run as stopped
        run.status = "stopped"
        run.finished_at = datetime.utcnow()
        db.add(run)
        await db.commit()

        # Mark any non-terminal results as error for clarity. Includes 'init'
        # results (created but never executed — e.g. the run page was never
        # opened): leaving them non-terminal kept the run's results stuck
        # after a stop.
        res_results = await db.execute(select(TestResult).where(TestResult.run_id == str(run.id)))
        results = res_results.scalars().all()
        changed = False
        for r in results:
            if getattr(r, "status", "") not in RESULT_TERMINAL_STATUSES:
                r.status = "error"
                r.failure_reason = "Stopped by user"
                db.add(r)
                changed = True
        if changed:
            await db.commit()
        
        # Save run summary
        await self._save_run_summary(db, run, list(results))

        await db.refresh(run)

        # A stopped run is terminal — notify the origin conversation (if any).
        if getattr(run, "wake_on_finish", False):
            self._schedule_eval_wake(str(run.id))
        return run

    # ---- Dashboard helpers (mock data for MVP) ----
    async def get_dashboard_metrics(self, db: AsyncSession, organization_id: str, current_user) -> TestMetricsSchema:
        """
        Return accurate, org-scoped metrics for the dashboard:
        - total_test_cases: count of TestCase in org
        - total_test_runs: distinct count of TestRun in org (via results -> cases -> suites)
        - last_result_status/last_result_at: latest TestResult in org
        """
        # Total test cases in organization
        total_cases_stmt = (
            select(func.count(TestCase.id))
            .select_from(TestCase)
            .join(TestSuite, TestCase.suite_id == TestSuite.id)
            .where(TestSuite.organization_id == str(organization_id))
            .where(TestCase.deleted_at.is_(None))
        )
        total_cases = (await db.execute(total_cases_stmt)).scalar_one() or 0

        # Total distinct runs that belong to organization (via results -> case -> suite filter)
        total_runs_stmt = (
            select(func.count(func.distinct(TestRun.id)))
            .select_from(TestRun)
            .join(TestResult, TestResult.run_id == TestRun.id)
            .join(TestCase, TestCase.id == TestResult.case_id)
            .join(TestSuite, TestSuite.id == TestCase.suite_id)
            .where(TestSuite.organization_id == str(organization_id))
        )
        total_runs = (await db.execute(total_runs_stmt)).scalar_one() or 0

        # Latest test result for the organization
        latest_result_stmt = (
            select(TestResult)
            .join(TestCase, TestCase.id == TestResult.case_id)
            .join(TestSuite, TestSuite.id == TestCase.suite_id)
            .where(TestSuite.organization_id == str(organization_id))
            .order_by(TestResult.created_at.desc())
            .limit(1)
        )
        latest_result = (await db.execute(latest_result_stmt)).scalar_one_or_none()
        last_status = getattr(latest_result, "status", None) if latest_result else None
        last_at = getattr(latest_result, "created_at", None) if latest_result else None

        return TestMetricsSchema(
            total_test_cases=int(total_cases),
            total_test_runs=int(total_runs),
            last_result_status=last_status,
            last_result_at=last_at,
        )

    async def get_suites_summary(self, db: AsyncSession, organization_id: str, current_user, case_filter=None, exclude_ids: Optional[set] = None) -> List[TestSuiteSummarySchema]:
        """Suites with counts and last-run info.

        ``case_filter`` narrows each suite's cases to the ones the caller may
        read before anything is counted — an unfiltered ``tests_count`` tells a
        single-agent manager how many evals exist for agents they cannot see.
        ``exclude_ids`` drops the suites on another agent's shelf
        (``eval_scope.hidden_suite_ids``); org-wide ones are always listed, as
        the authoring dropdown reads this list.
        """
        res = await db.execute(
            select(TestSuite)
            .where(TestSuite.organization_id == str(organization_id), TestSuite.deleted_at.is_(None), TestSuite.owner_folder_id.is_(None))
            .order_by(TestSuite.created_at.desc())
        )
        suites = [s for s in res.scalars().all() if str(s.id) not in (exclude_ids or ())]
        summaries: List[TestSuiteSummarySchema] = []
        for s in suites:
            # tests_count = number of cases in suite
            res_cases = await db.execute(
                select(TestCase).where(TestCase.suite_id == str(s.id), TestCase.deleted_at.is_(None))
            )
            cases = list(res_cases.scalars().all())
            if case_filter is not None:
                cases = list(case_filter(cases))
            tests_count = len(cases)
            # last run (by picking latest TestRun that includes this suite via results → cases)
            res_run = await db.execute(
                select(TestRun)
                .join(TestResult, TestResult.run_id == TestRun.id)
                .join(TestCase, TestCase.id == TestResult.case_id)
                .where(TestCase.suite_id == str(s.id))
                .order_by(TestRun.created_at.desc())
                .limit(1)
            )
            run = res_run.scalar_one_or_none()
            last_run_at = getattr(run, 'created_at', None)
            last_status = getattr(run, 'status', None) if run else None
            # pass_rate not computed here (requires aggregating latest run results); leave None
            pass_rate = None
            summaries.append(TestSuiteSummarySchema(
                id=str(s.id),
                name=s.name,
                tests_count=tests_count,
                last_run_at=last_run_at,
                last_status=last_status,
                pass_rate=pass_rate,
            ))
        return summaries

    # -------- New API: Batch create + execute (background) --------
    async def create_and_execute_background(
        self,
        db: AsyncSession,
        organization,
        current_user,
        case_ids: Optional[List[str]] = None,
        suite_id: Optional[str] = None,
        trigger_reason: Optional[str] = "manual",
        build_id: Optional[str] = None,
        origin_report_id: Optional[str] = None,
        origin_user_id: Optional[str] = None,
        wake_on_finish: bool = False,
        benchmark_model_id: Optional[str] = None,
        benchmark_harness_id: Optional[str] = None,
        scope_folder_ids: Optional[List[str]] = None,
    ) -> tuple[TestRun, List[TestResult]]:
        """``scope_folder_ids``: the calling conversation's folders (empty when
        it has none). None means the caller has no folder context, and
        folder-owned suites are refused."""
        await self._require_org_build(db, organization, build_id)
        # Resolve cases from inputs
        cases = await self._resolve_cases_inputs(db, str(organization.id), case_ids, suite_id)
        if not cases:
            raise HTTPException(status_code=400, detail="No test cases found")

        has_folder_suite = await db.scalar(select(TestSuite.id).where(TestSuite.id.in_({c.suite_id for c in cases}),
                                                TestSuite.owner_folder_id.is_not(None)).limit(1))
        folder_id = None
        roster: List[str] = []
        if has_folder_suite:
            if scope_folder_ids is None:
                raise HTTPException(409, "Select a folder to run this suite")
            folder_id = await self._pick_run_folder(db, cases, scope_folder_ids)
            roster = await self._authorize_folder_cases(db, organization, current_user, cases, folder_id)
        # Folder runs start through create_run, which resolves models its own way.
        await self._check_startable(
            db, organization, current_user, cases, check_models=not folder_id and not benchmark_model_id)
        # Seed case fixtures before resolving the build — seeding can promote
        # a new main build, and the run must execute against it.
        await self._apply_case_fixtures(db, organization, current_user, cases)

        in_progress_runs = await self._org_in_progress_runs(db, str(organization.id))

        # Resolve build_id up front (provided, else current main) so dedupe
        # compares what would actually be stored on the run.
        resolved_build_id = build_id
        if not resolved_build_id:
            from app.core.main_build import resolve_main_build_id
            resolved_build_id = await resolve_main_build_id(db, str(organization.id))

        # Dedupe: an identical run (same build, same case set) already executing
        # is returned instead of duplicated — this also absorbs tool retries.
        for existing in in_progress_runs:
            if (benchmark_model_id or (existing.trigger_reason or "").startswith("training-")) and existing.trigger_reason != trigger_reason:
                continue
            if existing.requested_by_user_id != str(current_user.id):
                continue
            if str(existing.build_id or "") != str(resolved_build_id or ""):
                continue
            prior = await db.execute(select(TestResult.case_id, TestResult.folder_id, TestResult.data_source_ids_json).where(
                TestResult.run_id == str(existing.id)))
            prior_targets = {cid: (fid, sorted(ids) if ids is not None else None) for cid, fid, ids in prior}
            targets = {case.id: (folder_id, sorted(case.data_source_ids_json or roster)) for case in cases}
            if prior_targets == targets:
                # Adopt the wake request so the asking conversation still gets
                # notified when the already-running run finishes.
                if wake_on_finish and origin_report_id and not getattr(existing, "wake_on_finish", False):
                    existing.origin_report_id = str(origin_report_id)
                    existing.origin_user_id = str(origin_user_id) if origin_user_id else None
                    existing.wake_on_finish = True
                    db.add(existing)
                    await db.commit()
                    await db.refresh(existing)
                existing_results = (
                    await db.execute(
                        select(TestResult).where(TestResult.run_id == str(existing.id)).order_by(TestResult.created_at.asc())
                    )
                ).scalars().all()
                existing.deduped = True  # transient, serialized by TestRunSchema
                return existing, list(existing_results)

        # Org-level concurrency cap. Runs older than the watch timeout are
        # excluded — a pre-existing stuck run (e.g. from before the background
        # finalizer existed) must not consume the budget forever.
        max_concurrent = DEFAULT_MAX_CONCURRENT_EVAL_RUNS
        try:
            settings = await organization.get_settings(db)
            configured = settings.get_config("max_concurrent_eval_runs", DEFAULT_MAX_CONCURRENT_EVAL_RUNS)
            if isinstance(configured, (int, float)) and int(configured) > 0:
                max_concurrent = int(configured)
        except Exception:
            pass
        from datetime import timedelta
        stale_cutoff = datetime.utcnow() - timedelta(seconds=CASE_WATCH_TIMEOUT_S + 60)
        countable = [
            r for r in in_progress_runs
            if (getattr(r, "started_at", None) or datetime.utcnow()) > stale_cutoff
        ]
        if len(countable) >= max_concurrent:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"{len(countable)} eval runs are already in progress "
                    f"(org limit {max_concurrent}). Wait for one to finish or stop it."
                ),
            )

        if folder_id:
            # Folder runs re-check their scope against the persisted TestResult
            # when the agent starts, so the results must exist first: create
            # them the way the folder's Evals panel does, then execute.
            run = await self.create_run(
                db, organization, current_user,
                case_ids=[str(c.id) for c in cases], trigger_reason=trigger_reason,
                build_id=resolved_build_id, folder_id=folder_id,
                origin_report_id=origin_report_id, origin_user_id=origin_user_id,
                wake_on_finish=wake_on_finish,
            )
            results = (await db.scalars(select(TestResult).where(
                TestResult.run_id == str(run.id)).order_by(TestResult.created_at.asc()))).all()
            asyncio.create_task(self._execute_run_headless(str(run.id), str(organization.id), str(current_user.id)))
            return run, list(results)

        # Create run
        case_names = [c.name for c in cases]
        preview = ", ".join(case_names[:2])
        remaining = max(0, len(case_names) - 2)
        title = preview + (f" +{remaining} more" if remaining > 0 else "")
        suite_ids_set = {str(c.suite_id) for c in cases}
        suite_ids_str = ",".join(sorted(suite_ids_set))

        run = TestRun(
            suite_ids=suite_ids_str,
            requested_by_user_id=str(current_user.id) if current_user else None,
            trigger_reason=trigger_reason or "manual",
            status="in_progress",
            started_at=datetime.utcnow(),
            title=title,
            build_id=resolved_build_id,
            origin_report_id=str(origin_report_id) if origin_report_id else None,
            origin_user_id=str(origin_user_id) if origin_user_id else None,
            wake_on_finish=bool(wake_on_finish and origin_report_id),
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)

        run_id, org_id, user_id = str(run.id), str(organization.id), str(current_user.id)
        try:
            return run, await self._start_run_cases(
                db, organization, current_user, run, cases, resolved_build_id,
                benchmark_model_id=benchmark_model_id, benchmark_harness_id=benchmark_harness_id,
            )
        except Exception as e:
            await self._abort_run(db, run_id, org_id, user_id, e)
            raise

    async def _start_run_cases(
        self, db: AsyncSession, organization, current_user, run: TestRun, cases: List[TestCase],
        resolved_build_id: Optional[str], *,
        benchmark_model_id: Optional[str], benchmark_harness_id: Optional[str],
    ) -> List[TestResult]:
        created_results: List[TestResult] = []
        watches: List[Dict[str, Any]] = []

        # For each case: create a report and kick off background completion via CompletionService
        for case in cases:
            report_title = f"Test Run · {case.name}"
            report = await self._create_stub_report(db, str(organization.id), str(current_user.id), report_title, ds_ids=getattr(case, "data_source_ids_json", None))

            if benchmark_model_id:
                report.model_id = benchmark_model_id
                report.harness_id = benchmark_harness_id
                await db.flush()

            # Build prompt schema for turn 1
            p = case.prompt_json or {}
            prompt = PromptSchema(
                content=p.get("content") or "",
                widget_id=None,
                step_id=None,
                mentions=p.get("mentions"),
                mode=p.get("mode"),
                model_id=None if benchmark_model_id else p.get("model_id"),
                reasoning_effort=p.get("reasoning_effort"),
            )
            completion_data = CompletionCreate(prompt=prompt)

            additional_turns = list(getattr(case, "additional_turns_json", None) or [])

            if benchmark_model_id:
                additional_turns = [{**turn, "prompt": {**turn.get("prompt", {}), "model_id": None}}
                                    for turn in additional_turns]

            # Create head+system and run agent in background using existing service
            # Pass resolved_build_id so agent uses correct instruction build
            v2 = await self.completions.create_completion(
                db=db,
                report_id=str(report.id),
                completion_data=completion_data,
                current_user=current_user,
                organization=organization,
                background=True,
                # A test case, not a prompt the user sent: never rate limited.
                count_as_user_prompt=False,
                build_id=resolved_build_id,
            )

            # Extract head completion id (user role) from the returned list
            head_id = None
            try:
                for c in (v2.completions or []):
                    if getattr(c, "role", None) == "user" and c.parent_id is None and str(getattr(c, "report_id", "")) == str(report.id):
                        head_id = str(c.id)
                        break
            except Exception:
                head_id = None

            # Multi-turn: thread remaining turns after turn 1's agent finishes.
            if additional_turns and head_id:
                asyncio.create_task(
                    self._run_additional_turns_background(
                        report_id=str(report.id),
                        head_completion_id=str(head_id),
                        additional_turns=additional_turns,
                        organization=organization,
                        current_user=current_user,
                        build_id=resolved_build_id,
                    )
                )

            result = TestResult(
                data_source_ids_json=list(case.data_source_ids_json or []),
                run_id=str(run.id),
                case_id=str(case.id),
                head_completion_id=str(head_id) if head_id else str(uuid.uuid4()),  # fallback placeholder
                status="in_progress",
                report_id=str(report.id),
                result_json={
                    "spec": {
                        "spec_version": (case.expectations_json or {}).get("spec_version") or 1,
                        "rules": (case.expectations_json or {}).get("rules") or [],
                        "order_mode": (case.expectations_json or {}).get("order_mode"),
                    },
                    "totals": {
                        "total": len(((case.expectations_json or {}).get("rules") or [])),
                        "passed": 0,
                        "failed": 0,
                        "duration_ms": None,
                    },
                    "rule_results": [],
                },
            )
            db.add(result)
            # Its agent is already running: save the link to it now, so that a
            # later case that fails to start can still stop it.
            await db.commit()
            created_results.append(result)
            watches.append({
                "report_id": str(report.id),
                "expected_turns": 1 + len(additional_turns),
            })

        # refresh results to include IDs
        for r in created_results:
            await db.refresh(r)
        for w, r in zip(watches, created_results):
            w["result_id"] = str(r.id)

        # Arm the background finalizer: waits for each case's agent turn(s),
        # evaluates expectations, finalizes the run, fires wake-on-finish.
        asyncio.create_task(
            self._watch_and_finalize(
                run_id=str(run.id),
                organization_id=str(organization.id),
                user_id=str(current_user.id),
                watches=watches,
            )
        )

        return created_results

    async def _run_additional_turns_background(
        self,
        *,
        report_id: str,
        head_completion_id: str,
        additional_turns: List[Dict[str, Any]],
        organization,
        current_user,
        build_id: Optional[str],
    ) -> None:
        """Run turns 2..N sequentially on the same report once turn 1 finishes.

        Each turn is dispatched via ``CompletionService.create_completion`` with
        ``background=False`` so we block until the agent terminates before
        dispatching the next turn. Opens its own async session because the
        request-scoped session is already closed by the time this runs.
        """

        async_session = create_async_session_factory()
        try:
            # Wait for turn 1's agent to leave in_progress.
            await self._await_head_completion_done(async_session, head_completion_id)

            for turn in additional_turns:
                p = (turn or {}).get("prompt") or {}
                prompt = PromptSchema(
                    content=p.get("content") or "",
                    widget_id=None,
                    step_id=None,
                    mentions=p.get("mentions"),
                    mode=p.get("mode"),
                    model_id=p.get("model_id"),
                    reasoning_effort=p.get("reasoning_effort"),
                )
                async with async_session() as session:
                    # Synchronous path: blocks until this turn's agent is done.
                    await self.completions.create_completion(
                        db=session,
                        report_id=str(report_id),
                        completion_data=CompletionCreate(prompt=prompt),
                        current_user=current_user,
                        organization=organization,
                        background=False,
                        build_id=build_id,
                        count_as_user_prompt=False,
                    )
        except Exception:
            # Best-effort; evaluator will observe whatever state the report
            # reached and mark the TestResult accordingly on the next status
            # poll / stream.
            pass

    async def _await_head_completion_done(
        self,
        async_session,
        head_completion_id: str,
        *,
        poll_interval_s: float = 1.0,
        timeout_s: float = 600.0,
    ) -> None:
        """Poll the system completion for a head until it reaches a terminal state."""
        import time
        terminal = {"success", "error", "stopped"}
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            async with async_session() as session:
                res = await session.execute(
                    select(Completion)
                    .where(
                        Completion.parent_id == str(head_completion_id),
                        Completion.role == "system",
                    )
                    .order_by(Completion.created_at.desc())
                    .limit(1)
                )
                sys_comp = res.scalar_one_or_none()
                if sys_comp is not None and getattr(sys_comp, "status", None) in terminal:
                    return
            await asyncio.sleep(poll_interval_s)

    # -------- Background finalizer (evaluate + finalize without a streaming client) --------

    async def _finalize_run_if_done(self, session: AsyncSession, run_id: str) -> Optional[TestRun]:
        """Stamp the run terminal (status/finished_at/summary_json) once every
        TestResult is terminal. Returns the run when it *just* transitioned,
        None otherwise. Safe to call from multiple watchers/streamers — the
        first caller to see all-terminal wins; later calls no-op."""
        run = (
            await session.execute(
                select(TestRun).where(TestRun.id == str(run_id)).execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if not run or run.status in RUN_TERMINAL_STATUSES:
            return None
        rows = (
            await session.execute(
                select(TestResult).where(TestResult.run_id == str(run_id)).execution_options(populate_existing=True)
            )
        ).scalars().all()
        statuses = [getattr(r, "status", "") for r in rows]
        if not rows or any(s not in RESULT_TERMINAL_STATUSES for s in statuses):
            return None
        run.finished_at = run.finished_at or datetime.utcnow()
        if any(s == "stopped" for s in statuses):
            run.status = "stopped"
        else:
            run.status = "success" if all(s not in {"fail", "error"} for s in statuses) else "error"
        run.summary_json = summarize_statuses(statuses)
        session.add(run)
        await session.commit()
        await session.refresh(run)
        return run

    def _schedule_eval_wake(self, run_id: str) -> None:
        """Arm the durable run-finished wake for a run.

        Registers a one-shot APScheduler job on the shared jobstore (same
        pattern as WaitService). Fires ~immediately in the normal case; if the
        worker dies before it runs, it recovers on restart via
        misfire_grace_time. Idempotent by ``run_id`` — a second schedule for
        the same run replaces the first, so the finalizer and a live
        ``stream_run`` client both calling this collapse to one job. Best-effort:
        a scheduler hiccup must never block run finalization.
        """
        try:
            from app.core.scheduler import scheduler
            job_id = _eval_wake_job_id(str(run_id))
            scheduler.add_job(
                func=run_eval_wake,
                trigger="date",
                run_date=datetime.now(timezone.utc),
                id=job_id,
                kwargs={"job_id": job_id, "run_id": str(run_id)},
                replace_existing=True,
                misfire_grace_time=3600,  # survive a worker restart within the hour
            )
        except Exception as e:
            logging.warning(f"failed to schedule eval wake for run {run_id}: {e}")

    async def _fire_eval_wake(self, run_id: str) -> None:
        """Deliver the wake-on-finish completion for a terminal run.

        Ordering is deliberate: the wake completion is created FIRST, and
        ``wake_on_finish`` is cleared only AFTER it succeeds. So a crash between
        the two re-fires (the durable job / a later schedule finds the flag
        still set) rather than silently dropping the notification — at-least-once
        delivery, with duplicates absorbed by the 'already handled, acknowledge
        and stop' text in the wake prompt.
        """
        async_session = create_async_session_factory()
        try:
            # 1. Eligibility snapshot — do NOT clear the flag yet.
            async with async_session() as session:
                run = (
                    await session.execute(select(TestRun).where(TestRun.id == str(run_id)))
                ).scalar_one_or_none()
                if (
                    not run
                    or not getattr(run, "wake_on_finish", False)
                    or not getattr(run, "origin_report_id", None)
                    or run.status not in RUN_TERMINAL_STATUSES
                ):
                    return
                origin_report_id = str(run.origin_report_id)
                origin_user_id = str(run.origin_user_id) if run.origin_user_id else None
                summary = dict(run.summary_json or {})
                run_status = run.status
                run_title = run.title

            from app.models.user import User
            from app.models.organization import Organization as _Org

            # 2. Create the visible wake completion.
            async with async_session() as session:
                report = await session.get(Report, origin_report_id)
                if not report or getattr(report, "deleted_at", None):
                    logging.warning(f"eval wake {run_id}: origin report gone")
                    return
                user = await session.get(User, origin_user_id) if origin_user_id else None
                organization = await session.get(_Org, str(report.organization_id))
                if not user or not organization:
                    logging.warning(f"eval wake {run_id}: origin user/org gone")
                    return
                # Same fire-time rule as wait wake-ups: the run was started
                # while the user could act; a deactivated or removed user must
                # not have an agent turn run as them when it finishes.
                from app.core.permission_resolver import principal_can_act_in_org
                if not await principal_can_act_in_org(session, user, str(organization.id)):
                    logging.warning(
                        f"eval wake {run_id}: user {origin_user_id} deactivated or left org; dropping"
                    )
                    return

                passed = summary.get("passed", 0)
                total = summary.get("total", 0)
                errors = summary.get("errors", 0)
                counts = f"{passed}/{total} passed" + (f", {errors} errored" if errors else "")
                wake_prompt = (
                    f"[Eval run finished] Run '{run_title}' ({run_id}) completed with "
                    f"status {run_status} ({counts}). Read the results "
                    f"with get_eval_run and report back to the user. If this run was "
                    f"already handled in the conversation, acknowledge briefly and stop."
                )
                # Machine turn: a visible event strip + hidden trigger, not a
                # fake user bubble. mode='training' — run_eval is training-only,
                # so the origin conversation is a training session; without it
                # the woken turn runs in chat mode where get_eval_run isn't in
                # the catalog and the agent can't actually read the results.
                from app.services.machine_turn import run_machine_turn

                await run_machine_turn(
                    session,
                    report=report,
                    user=user,
                    organization=organization,
                    summary=(
                        f"Eval run '{run_title}' finished — "
                        f"{counts} ({run_status})"
                    ),
                    trigger_source="eval_run",
                    message_type="eval_run_event",
                    instruction=wake_prompt,
                    # Structured fields so the frontend renders a locale-aware
                    # label (the summary string above is only the fallback).
                    meta={
                        "run_id": run_id,
                        "title": run_title,
                        "status": run_status,
                        "passed": passed,
                        "total": total,
                        "errors": errors,
                    },
                    mode="training",
                )

            # 3. Mark the wake delivered — only now that the completion exists.
            async with async_session() as session:
                run = (
                    await session.execute(select(TestRun).where(TestRun.id == str(run_id)))
                ).scalar_one_or_none()
                if run is not None and getattr(run, "wake_on_finish", False):
                    run.wake_on_finish = False
                    session.add(run)
                    await session.commit()
        except Exception as e:
            logging.error(f"eval wake for run {run_id} failed: {e}")

    async def _evaluate_report_result(
        self,
        session: AsyncSession,
        *,
        run_id: str,
        report_id: str,
        organization,
        current_user,
        org_settings,
        small_model,
    ) -> Optional[str]:
        """Evaluate a finished case report and persist its TestResult.

        Mirrors the terminal-completion branch of ``stream_run``. Returns the
        persisted status, or None when the result was already terminal
        (evaluated by a concurrent streamer)."""
        _run, result_row, case_row, expectations = await self.evaluator.resolve_by_run_and_report(
            session, str(run_id), str(report_id)
        )
        if getattr(result_row, "status", "") in RESULT_TERMINAL_STATUSES:
            return None
        snapshot = await self.evaluator.build_final_snapshot(session, str(report_id))
        try:
            judge = Judge(model=small_model, organization_settings=org_settings) if eval_judge_model_allowed(small_model) else None
        except Exception:
            judge = None

        # Latest system completion for this report → AgentExecution metadata
        agent_execution_id = None
        run_duration_ms = None
        agent_meta: Dict[str, Any] = {}
        try:
            sys_row = (
                await session.execute(
                    select(Completion)
                    .where(
                        Completion.report_id == str(report_id),
                        Completion.role == "system",
                    )
                    .order_by(Completion.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if sys_row is not None:
                res_exec = await session.execute(
                    select(AgentExecution)
                    .where(AgentExecution.completion_id == str(sys_row.id))
                    .order_by(AgentExecution.created_at.desc())
                    .limit(1)
                )
                ae = res_exec.scalar_one_or_none()
                if ae:
                    agent_execution_id = str(ae.id)
                    run_duration_ms = getattr(ae, "total_duration_ms", None)
                    agent_meta = _agent_metadata_from_execution(ae)
                    try:
                        from app.models.plan_decision import PlanDecision as _PD
                        n_iter = (await session.execute(
                            select(func.count(_PD.id)).where(_PD.agent_execution_id == str(ae.id))
                        )).scalar_one() or 0
                        agent_meta["total_iterations"] = int(n_iter)
                    except Exception:
                        pass
        except Exception:
            pass

        case_prompt_text = ""
        try:
            cj = getattr(case_row, "prompt_json", None) or {}
            case_prompt_text = cj.get("content") or ""
        except Exception:
            case_prompt_text = ""

        agent_error = await self.evaluator.agent_error(session, str(report_id))
        status, result_json = await self.evaluator.evaluate_final(
            db=session,
            expectations=expectations,
            snapshot=snapshot,
            report_id=str(report_id),
            case_prompt_text=case_prompt_text,
            judge=judge,
            organization=organization,
            current_user=current_user,
            run_duration_ms=run_duration_ms,
            agent_metadata=agent_meta,
            agent_error=agent_error,
        )
        failure_reason = None
        if status == "error":
            # Without an agent error, a judge that could not answer is why.
            failure_reason = agent_error or next(
                (rr.message for rr in result_json.rule_results if rr.status == "skipped"), None)
        await self.evaluator.persist_result_json(
            db=session,
            result=result_row,
            status=status,
            result_json=result_json,
            failure_reason=failure_reason,
            agent_execution_id=agent_execution_id,
        )
        return status

    async def _watch_case(
        self,
        async_session,
        *,
        run_id: str,
        result_id: str,
        report_id: str,
        expected_turns: int,
        organization_id: str,
        user_id: str,
        timeout_s: float = CASE_WATCH_TIMEOUT_S,
    ) -> None:
        """Wait for a case's agent turn(s) to finish, then evaluate + persist."""
        import time as _time

        deadline = _time.monotonic() + timeout_s
        timed_out = True
        while _time.monotonic() < deadline:
            async with async_session() as session:
                result_row = await session.get(TestResult, str(result_id))
                if result_row is not None and getattr(result_row, "status", "") in RESULT_TERMINAL_STATUSES:
                    return  # evaluated elsewhere (e.g. a live stream_run client)
                sys_rows = (
                    await session.execute(
                        select(Completion.status).where(
                            Completion.report_id == str(report_id),
                            Completion.role == "system",
                            # Sub-agent children are hidden completions: neither a
                            # turn nor "the agent still working" for this case.
                            (Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent"),
                        )
                    )
                ).scalars().all()
                terminal_n = sum(1 for s in sys_rows if s in {"success", "error", "stopped"})
                any_in_progress = any(s == "in_progress" for s in sys_rows)
                # Wave-aware terminal state (docs/design/sub-agents.md): a turn that
                # launched sub-agents ends while they run; the case is finished
                # only once every wave fanned in and its reply is terminal.
                waves_open = await self._sub_agent_waves_pending(session, str(report_id))
                # An errored turn settles the case; later turns may never start.
                done = "error" in sys_rows or terminal_n >= max(1, int(expected_turns))
                if done and not any_in_progress and not waves_open:
                    timed_out = False
                    break
            await asyncio.sleep(2.0)

        from app.models.user import User
        from app.models.organization import Organization as _Org

        async with async_session() as session:
            try:
                if timed_out:
                    result_row = await session.get(TestResult, str(result_id))
                    if result_row is not None and getattr(result_row, "status", "") not in RESULT_TERMINAL_STATUSES:
                        result_row.status = "error"
                        result_row.failure_reason = f"Timed out after {int(timeout_s)}s waiting for the agent to finish"
                        session.add(result_row)
                        await session.commit()
                    return

                organization = await session.get(_Org, str(organization_id))
                current_user = await session.get(User, str(user_id))
                org_settings = await organization.get_settings(session) if organization else None
                small_model = None
                try:
                    small_model = await self.completions.llm_service.get_default_model(
                        session, organization, current_user, is_small=True
                    )
                except Exception:
                    small_model = None
                await self._evaluate_report_result(
                    session,
                    run_id=str(run_id),
                    report_id=str(report_id),
                    organization=organization,
                    current_user=current_user,
                    org_settings=org_settings,
                    small_model=small_model,
                )
            except Exception as e:
                logging.exception(f"eval watcher: case evaluation failed for result {result_id}: {e}")
                try:
                    result_row = await session.get(TestResult, str(result_id))
                    if result_row is not None and getattr(result_row, "status", "") not in RESULT_TERMINAL_STATUSES:
                        result_row.status = "error"
                        result_row.failure_reason = f"Evaluation failed: {e}"
                        session.add(result_row)
                        await session.commit()
                except Exception:
                    pass

    async def _watch_and_finalize(
        self,
        *,
        run_id: str,
        organization_id: str,
        user_id: str,
        watches: List[Dict[str, Any]],
    ) -> None:
        """Background task armed by ``create_and_execute_background``: drive
        every case to a terminal TestResult, finalize the run, fire the wake.

        This is what makes background runs self-contained — before this,
        evaluation only ever happened inside ``stream_run``, so a run nobody
        streamed stayed 'in_progress' forever."""
        async_session = create_async_session_factory()
        try:
            await asyncio.gather(
                *[
                    self._watch_case(
                        async_session,
                        run_id=str(run_id),
                        result_id=str(w["result_id"]),
                        report_id=str(w["report_id"]),
                        expected_turns=int(w.get("expected_turns") or 1),
                        organization_id=str(organization_id),
                        user_id=str(user_id),
                    )
                    for w in watches
                ]
            )
        except Exception as e:
            logging.exception(f"eval watcher: run {run_id} watch failed: {e}")
        try:
            async with async_session() as session:
                finalized = await self._finalize_run_if_done(session, str(run_id))
            if finalized is not None and getattr(finalized, "wake_on_finish", False):
                self._schedule_eval_wake(str(run_id))
        except Exception as e:
            logging.exception(f"eval watcher: run {run_id} finalize failed: {e}")

    async def _sub_agent_waves_pending(self, db: AsyncSession, report_id: str) -> bool:
        """True while a sub-agent wave of the report is live, or fanned in but its
        fan-in reply (trigger_source=sub_agent_wave) has not reached a terminal
        status yet."""
        try:
            from app.models.sub_agent import SubAgentWave
            live = (await db.execute(
                select(func.count(SubAgentWave.id)).where(
                    SubAgentWave.report_id == report_id,
                    SubAgentWave.status.in_(("collecting", "running", "firing")),
                )
            )).scalar() or 0
            if live:
                return True
            fanned = (await db.execute(
                select(func.count(SubAgentWave.id)).where(
                    SubAgentWave.report_id == report_id,
                    SubAgentWave.status.in_(("done", "timed_out")),
                )
            )).scalar() or 0
            if not fanned:
                return False
            replies = (await db.execute(
                select(Completion.status).where(
                    Completion.report_id == report_id,
                    Completion.role == "system",
                    Completion.trigger_source == "sub_agent_wave",
                )
            )).scalars().all()
            terminal = sum(1 for st in replies if st in {"success", "error", "stopped"})
            return terminal < fanned
        except Exception:
            return False

    async def _org_in_progress_runs(self, db: AsyncSession, organization_id: str) -> List[TestRun]:
        """All in-progress runs belonging to this org (scoped via the suite chain)."""
        rows = (
            await db.execute(
                select(TestRun).where(TestRun.status == "in_progress").execution_options(populate_existing=True)
            )
        ).scalars().all()
        out: List[TestRun] = []
        for run in rows:
            sids = [s for s in (run.suite_ids or "").split(",") if s]
            if not sids:
                continue
            org_row = (
                await db.execute(
                    select(TestSuite.id)
                    .where(TestSuite.id == sids[0])
                    .where(TestSuite.organization_id == str(organization_id))
                )
            ).first()
            if org_row is not None:
                out.append(run)
        return out

    # -------- Run comparison (build-over-build) --------

    async def compare_runs(
        self,
        db: AsyncSession,
        organization_id: str,
        current_user,
        run_id: str,
        against_run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Compare a run's per-case outcomes against a baseline run.

        Default baseline: the most recent terminal run started before this one
        that shares at least one case. Flip semantics (relative to baseline →
        this run): fixed = fail/error→pass, regressed = pass→fail/error,
        added/removed = case present in only one of the runs.
        """
        run = await self.get_run(db, organization_id, current_user, run_id)
        run_rows = (
            await db.execute(
                select(TestResult, TestCase.name)
                .join(TestCase, TestCase.id == TestResult.case_id)
                .where(TestResult.run_id == str(run.id))
            )
        ).all()
        run_status_by_case = {str(r.case_id): (r.status or "", name) for r, name in run_rows}

        # The baseline is a second run the caller reads (title, build, summary,
        # per-case statuses), so it needs the same read authority as the main
        # run: org-level eval admins see any; a per-agent manager only a run
        # whose every case they may view. Unreadable candidates are skipped.
        from app.core.eval_scope import eval_agent_scope, can_view_case
        _unscoped, _agent_ids = await eval_agent_scope(
            db, str(current_user.id), str(organization_id)
        )

        async def _readable(r: TestRun) -> bool:
            if _unscoped:
                return True
            cids = (await db.execute(
                select(TestResult.case_id).where(TestResult.run_id == str(r.id))
            )).scalars().all()
            cases = (await db.execute(
                select(TestCase).where(TestCase.id.in_([str(c) for c in cids] or [""]))
            )).scalars().all()
            return bool(cases) and all(can_view_case(c, _unscoped, _agent_ids) for c in cases)

        base_run: Optional[TestRun] = None
        if against_run_id:
            base_run = await self.get_run(db, organization_id, current_user, against_run_id)
            if not await _readable(base_run):
                raise HTTPException(status_code=404, detail="Test run not found")
        else:
            candidates = (
                await db.execute(
                    select(TestRun)
                    .where(TestRun.id != str(run.id))
                    .where(TestRun.status.in_(list(RUN_TERMINAL_STATUSES)))
                    .where(TestRun.created_at <= run.created_at)
                    .order_by(TestRun.created_at.desc())
                    .limit(50)
                )
            ).scalars().all()
            for cand in candidates:
                # Org scope via suite chain (same guard get_run uses).
                sids = [s for s in (cand.suite_ids or "").split(",") if s]
                if not sids:
                    continue
                in_org = (
                    await db.execute(
                        select(TestSuite.id)
                        .where(TestSuite.id == sids[0])
                        .where(TestSuite.organization_id == str(organization_id))
                    )
                ).first()
                if in_org is None:
                    continue
                cand_case_ids = set(
                    (await db.execute(
                        select(TestResult.case_id).where(TestResult.run_id == str(cand.id))
                    )).scalars().all()
                )
                if {str(x) for x in cand_case_ids} & set(run_status_by_case.keys()):
                    if not await _readable(cand):
                        continue
                    base_run = cand
                    break

        def _run_brief(r: Optional[TestRun]) -> Optional[Dict[str, Any]]:
            if r is None:
                return None
            return {
                "id": str(r.id),
                "title": r.title,
                "status": r.status,
                "build_id": str(r.build_id) if r.build_id else None,
                "build_number": getattr(r, "build_number", None),
                "finished_at": r.finished_at.isoformat() if getattr(r, "finished_at", None) else None,
                "summary": r.summary_json or {},
            }

        if base_run is None:
            return {
                "run": _run_brief(run),
                "against_run": None,
                "cases": [],
                "summary": {"fixed": 0, "regressed": 0, "same": 0, "added": len(run_status_by_case), "removed": 0},
            }

        base_rows = (
            await db.execute(
                select(TestResult, TestCase.name)
                .join(TestCase, TestCase.id == TestResult.case_id)
                .where(TestResult.run_id == str(base_run.id))
            )
        ).all()
        base_status_by_case = {str(r.case_id): (r.status or "", name) for r, name in base_rows}

        failing = {"fail", "error"}
        cases: List[Dict[str, Any]] = []
        summary = {"fixed": 0, "regressed": 0, "same": 0, "added": 0, "removed": 0}
        for cid in sorted(set(run_status_by_case) | set(base_status_by_case)):
            cur = run_status_by_case.get(cid)
            base = base_status_by_case.get(cid)
            if cur and not base:
                flip = "added"
            elif base and not cur:
                flip = "removed"
            else:
                cur_s, base_s = cur[0], base[0]
                if base_s in failing and cur_s == "pass":
                    flip = "fixed"
                elif base_s == "pass" and cur_s in failing:
                    flip = "regressed"
                else:
                    flip = "same"
            summary[flip] += 1
            cases.append({
                "case_id": cid,
                "case_name": (cur or base)[1],
                "base_status": base[0] if base else None,
                "status": cur[0] if cur else None,
                "flip": flip,
            })

        return {
            "run": _run_brief(run),
            "against_run": _run_brief(base_run),
            "cases": cases,
            "summary": summary,
        }

    # -------- New API: Run status with embedded completions (polling) --------
    async def get_run_status_with_completions(self, db: AsyncSession, organization, current_user, run_id: str, limit: int = 50):
        # Load run and validate
        run = await self.get_run(db, str(organization.id), current_user, run_id)
        # Get all results
        res = await db.execute(select(TestResult).where(TestResult.run_id == str(run.id)).order_by(TestResult.created_at.asc()))
        results = res.scalars().all()
        # Normalize empty result_json dicts to None for response validation
        for r in results:
            try:
                if isinstance(getattr(r, "result_json", None), dict) and not getattr(r, "result_json"):
                    r.result_json = None
            except Exception:
                pass
        await self._attach_case_names(db, results)

        # For each result, fetch completions v2 (limited) and unwrap to list
        from app.schemas.completion_v2_schema import CompletionV2Schema
        items: List[dict] = []
        for r in results:
            try:
                v2 = await self.completions.get_completions_v2(db, str(r.report_id), organization=organization, current_user=current_user, limit=limit)
            except Exception:
                v2 = None
            completions_list: List[CompletionV2Schema] = []
            if v2 and getattr(v2, "completions", None):
                completions_list = list(v2.completions)
            items.append({
                "result": r,
                "report_id": str(r.report_id),
                "completions": completions_list,
            })
        return run, items

    async def get_test_completions(self, db: AsyncSession, organization, current_user, run_id: str, limit: int = 10):
        """
        Lightweight helper that returns recent completions per result for a test run.
        Shape: [{ 'result_id': str, 'report_id': str, 'completions': [CompletionV2Schema, ...] }, ...]
        """
        run, items = await self.get_run_status_with_completions(db, organization, current_user, run_id, limit=limit)
        out: list[dict] = []
        for it in items:
            try:
                result = it.get("result")
                out.append({
                    "result_id": str(getattr(result, "id")),
                    "report_id": it.get("report_id"),
                    "completions": it.get("completions") or [],
                })
            except Exception:
                pass
        return out

    # -------- New API: Per-result streaming using existing CompletionService --------
    async def stream_result(self, db: AsyncSession, organization, current_user, result_id: str):
        # Get result, case, report
        result = await self.get_result(db, str(organization.id), current_user, result_id)
        res_case = await db.execute(select(TestCase).where(TestCase.id == str(result.case_id)))
        case = res_case.scalar_one_or_none()
        if not case:
            raise HTTPException(status_code=404, detail="Test case not found")

        p = case.prompt_json or {}
        prompt = PromptSchema(
            content=p.get("content") or "",
            widget_id=None,
            step_id=None,
            mentions=p.get("mentions"),
            mode=p.get("mode"),
            model_id=p.get("model_id"),
            reasoning_effort=p.get("reasoning_effort"),
        )
        completion_data = CompletionCreate(prompt=prompt)
        # Get build_id from the run
        run = await self.get_run(db, str(organization.id), current_user, str(result.run_id))
        build_id = str(run.build_id) if run.build_id else None
        # Delegate to existing streaming method (creates head+system and streams AgentV2)
        return await self.completions.create_completion_stream(
            db=db,
            report_id=str(result.report_id),
            completion_data=completion_data,
            current_user=current_user,
            organization=organization,
            build_id=build_id,
            count_as_user_prompt=False,
        )

    # -------- New API: Run-level streaming (start all INIT results and stream status updates) --------
    async def _execute_result_agent(
        self,
        *,
        central_queue: "asyncio.Queue",
        eq: CompletionEventQueue,
        result_id: str,
        run_id: str,
        build_id: Optional[str],
        report_id: str,
        head_id: str,
        system_completion_id: str,
        case_id: str,
        organization_id: str,
        user_id: str,
        model_pk: Optional[str],
        small_model_pk: Optional[str],
        routing_meta: Dict[str, Any],
        prompt_mode: Optional[str],
    ) -> None:
        """Run one eval case's agent to completion and evaluate its result.

        Spawned per result by ``stream_run``. Takes only plain ids plus this
        result's queues: every ORM row is re-loaded in the task's own session.
        A closure over ``stream_run``'s loop variables late-binds (the task
        first runs at the loop's next await, after r/head/system_completion
        have moved on to another result), and sharing the request session's
        instances across concurrently running tasks crashes with
        MissingGreenlet on expired-attribute lazy loads.
        """
        from app.schemas.sse_schema import SSEEvent
        from app.models.llm_model import LLMModel
        from app.models.user import User as _User

        async def _persist_error(reason: str) -> None:
            # Fresh session — the task session may be in a tainted
            # transactional state after main_execution raised.
            try:
                _sf = create_async_session_factory()
                async with _sf() as _s:
                    row = await _s.get(TestResult, str(result_id))
                    if row is not None and getattr(row, "status", "") not in RESULT_TERMINAL_STATUSES:
                        row.status = "error"
                        row.failure_reason = reason
                        _s.add(row)
                        await _s.commit()
            except Exception as pe:
                logging.warning(f"[stream_run] failed to persist error status for result={result_id}: {pe!r}")

        async def _emit(event: str, data: Dict[str, Any]) -> None:
            try:
                await central_queue.put((str(result_id), SSEEvent(
                    event=event, completion_id=str(system_completion_id), data=data,
                )))
            except Exception:
                pass

        async_session = create_async_session_factory()
        try:
            async with async_session() as session:
                organization = await session.get(Organization, str(organization_id))
                current_user = await session.get(_User, str(user_id))
                model = await session.get(LLMModel, str(model_pk)) if model_pk else None
                small_model = await session.get(LLMModel, str(small_model_pk)) if small_model_pk else None
                report_obj = await session.get(Report, str(report_id))
                head_obj = await session.get(Completion, str(head_id))
                system_obj = await session.get(Completion, str(system_completion_id))
                if not all([organization, current_user, model, report_obj, head_obj, system_obj]):
                    await _emit("completion.error", {"result_id": str(result_id), "error": "Failed to initialize agent execution"})
                    await _persist_error("Failed to initialize agent execution")
                    await _emit("result.update", {"result_id": str(result_id), "status": "error", "failure_reason": "Failed to initialize agent execution"})
                    return
                org_settings = await organization.get_settings(session)
                # The run's working set. A case that pins agents runs against
                # exactly those; an agent-less case is Auto and resolves to the
                # agents the run user can access — without which it would run
                # against nothing at all, despite being authored as "every
                # agent" (see routes/test.py::_require_case_authority).
                from app.ai.tools.implementations.agent_focus_common import prepare_run_agents
                run_agents, clients = await prepare_run_agents(
                    session, organization, current_user, report_obj,
                    self.completions.data_source_service,
                )
                # Pre-load files relationship in async context to avoid greenlet error in AgentV2.__init__
                _ = getattr(report_obj, "files", [])
                agent = AgentV2(
                    db=session,
                    organization=organization,
                    organization_settings=org_settings,
                    model=model,
                    small_model=small_model,
                    mode=prompt_mode,
                    report=report_obj,
                    messages=[],
                    head_completion=head_obj,
                    system_completion=system_obj,
                    widget=None,
                    step=None,
                    event_queue=eq,
                    clients=clients,
                    data_sources=run_agents,
                    build_id=str(build_id) if build_id else None,
                    routing_meta=routing_meta,
                )
                await agent.main_execution()

                # Multi-turn: run any follow-up turns on the same report
                # before evaluating. The evaluator already scans the whole
                # report, so global expectations cover the entire multi-turn
                # trace.
                prev_system = system_obj
                case_row_multi = await session.get(TestCase, str(case_id))
                additional_turns = list(getattr(case_row_multi, "additional_turns_json", None) or [])
                for turn in additional_turns:
                    tp = (turn or {}).get("prompt") or {}
                    next_head = Completion(
                        prompt={
                            "content": tp.get("content") or "",
                            "widget_id": None,
                            "step_id": None,
                            "mentions": tp.get("mentions"),
                            "mode": tp.get("mode"),
                            "model_id": tp.get("model_id"),
                        },
                        model=model.model_id,
                        report_id=report_obj.id,
                        parent_id=prev_system.id,
                        turn_index=(prev_system.turn_index or 0) + 1,
                        message_type="table",
                        role="user",
                        status="success",
                        # Carry user_id from the original head so downstream
                        # tools (e.g. create_artifact) see a real user and
                        # don't violate NOT NULL constraints.
                        user_id=getattr(head_obj, "user_id", None),
                    )
                    session.add(next_head)
                    await session.commit()
                    await session.refresh(next_head)

                    next_system = Completion(
                        prompt=None,
                        completion={"content": ""},
                        model=model.model_id,
                        report_id=report_obj.id,
                        parent_id=next_head.id,
                        turn_index=next_head.turn_index + 1,
                        message_type="table",
                        role="system",
                        status="in_progress",
                    )
                    session.add(next_system)
                    await session.commit()
                    await session.refresh(next_system)

                    try:
                        await central_queue.put((str(result_id), SSEEvent(
                            event="completion.started",
                            completion_id=str(next_system.id),
                            data={
                                "result_id": str(result_id),
                                "system_completion_id": str(next_system.id),
                                "head_completion_id": str(next_head.id),
                                "turn_index": next_head.turn_index,
                            },
                        )))
                    except Exception:
                        pass

                    turn_agent = AgentV2(
                        db=session,
                        organization=organization,
                        organization_settings=org_settings,
                        model=model,
                        small_model=small_model,
                        mode=tp.get("mode"),
                        report=report_obj,
                        messages=[],
                        head_completion=next_head,
                        system_completion=next_system,
                        widget=None,
                        step=None,
                        event_queue=eq,
                        clients=clients,
                        data_sources=run_agents,
                        build_id=str(build_id) if build_id else None,
                        routing_meta=routing_meta,
                    )
                    await turn_agent.main_execution()
                    prev_system = next_system

                # Wave-aware (docs/design/sub-agents.md): a turn that launched
                # sub-agents ends while they run, and the fan-in reply is a
                # later machine turn on the report. Hold the evaluation until
                # every wave fanned in and its reply is terminal, bounded by
                # the same ceiling the background watcher uses.
                import time as _time
                _wave_deadline = _time.monotonic() + CASE_WATCH_TIMEOUT_S
                while await self._sub_agent_waves_pending(session, str(report_id)):
                    if _time.monotonic() > _wave_deadline:
                        logging.getLogger(__name__).warning("eval result %s: sub-agent wave still open at the watch ceiling; evaluating as is", result_id)
                        break
                    await asyncio.sleep(2.0)

                # After the final turn, evaluate assertions and persist the
                # TestResult (same code path the background watcher uses).
                try:
                    status = await self._evaluate_report_result(
                        session,
                        run_id=str(run_id),
                        report_id=str(report_id),
                        organization=organization,
                        current_user=current_user,
                        org_settings=org_settings,
                        small_model=small_model,
                    )
                    if status is not None:
                        row = await session.get(TestResult, str(result_id))
                        payload: Dict[str, Any] = {"result_id": str(result_id), "status": status}
                        rj = getattr(row, "result_json", None) if row is not None else None
                        if isinstance(rj, dict) and rj:
                            payload["result_json"] = rj
                        if row is not None and row.failure_reason:
                            payload["failure_reason"] = row.failure_reason
                        await _emit("result.update", payload)
                except Exception as e:
                    await _persist_error(f"Evaluation failed: {e}")
                    await _emit("result.update", {"result_id": str(result_id), "status": "error", "failure_reason": str(e)})
        except Exception as e:
            await _emit("completion.error", {"result_id": str(result_id), "error": str(e)})
            await _persist_error(str(e))
            # ALWAYS emit a terminal result.update, even if the persist above
            # failed, so the streamer can mark this result finished and close
            # the stream cleanly instead of hanging until the client times out.
            await _emit("result.update", {"result_id": str(result_id), "status": "error", "failure_reason": str(e)})
        finally:
            eq.finish()

    async def stream_run(self, db: AsyncSession, organization, current_user, run_id: str):
        """
        Start execution for any INIT results in a run and stream high-level status updates.
        Note: logs/blocks are available via per-result completion APIs; this stream focuses on lifecycle.
        """
        from app.schemas.sse_schema import SSEEvent, format_sse_event
        from fastapi.responses import StreamingResponse
        import asyncio

        # Validate run and fetch results
        run = await self.get_run(db, str(organization.id), current_user, run_id)
        res = await db.execute(select(TestResult).where(TestResult.run_id == str(run.id)).order_by(TestResult.created_at.asc()))
        results = res.scalars().all()
        result_id_to_status: dict[str, str] = {str(r.id): getattr(r, "status", "") for r in results}

        async def start_pending_with_queues(central_queue: "asyncio.Queue[tuple[str, SSEEvent]]"):
            """
            For each INIT result, create a system completion and start AgentV2 with an event queue.
            Forward events into central_queue with the result_id.
            """
            async def forward_events(res_id: str, q: CompletionEventQueue):
                async for ev in q.get_events():
                    try:
                        # Wrap data with result_id to allow demux on client
                        if isinstance(ev.data, dict):
                            data = dict(ev.data)
                            data["result_id"] = res_id
                        else:
                            data = {"result_id": res_id, "payload": ev.data}
                        wrapped = SSEEvent(event=ev.event, completion_id=ev.completion_id, data=data)
                        await central_queue.put((res_id, wrapped))
                    except Exception:
                        pass

            org_settings = await organization.get_settings(db)

            # Results whose execution this streamer starts (or observes still
            # in flight) — handed to _watch_and_finalize after the loop.
            watches: List[Dict[str, Any]] = []

            for r in results:
                # Process results that are not terminal; include both 'init' and 'in_progress'
                if getattr(r, "status", "") in {"pass", "fail", "error", "stopped", "success"}:
                    continue

                # Load case + head completion
                res_case = await db.execute(select(TestCase).where(TestCase.id == str(r.case_id)))
                case = res_case.scalar_one_or_none()
                if not case:
                    continue
                head = await db.get(Completion, str(r.head_completion_id))
                if not head:
                    continue
                # Pre-store expectations spec into result_json so UI shows pending assertions immediately.
                # Only backfill when the snapshot is missing to avoid overwriting historical specs.
                try:
                    spec_raw = dict(getattr(r, "result_json", {}) or {}).get("spec")
                    existing_rules = []
                    if isinstance(spec_raw, dict):
                        existing_rules = spec_raw.get("rules") or []
                    if not existing_rules:
                        case_spec_raw = dict(getattr(case, "expectations_json", {}) or {})
                        rules = list(case_spec_raw.get("rules") or [])
                        current_rj = getattr(r, "result_json", None)
                        if not isinstance(current_rj, dict):
                            current_rj = {}
                        current_rj["spec"] = {
                            "spec_version": case_spec_raw.get("spec_version") or 1,
                            "rules": rules,
                            "order_mode": case_spec_raw.get("order_mode"),
                        }
                        existing_rules = rules
                        r.result_json = current_rj
                    # Ensure totals present and aligned with whichever spec we're using
                    current_rj = getattr(r, "result_json", None)
                    if isinstance(current_rj, dict):
                        totals = dict(current_rj.get("totals") or {})
                        totals.setdefault("passed", 0)
                        totals.setdefault("failed", 0)
                        totals.setdefault("duration_ms", None)
                        totals["total"] = len(existing_rules or [])
                        current_rj["totals"] = totals
                        if not isinstance(current_rj.get("rule_results"), list):
                            current_rj["rule_results"] = []
                        r.result_json = current_rj
                        db.add(r)
                        await db.commit()
                except Exception:
                    pass
                # Detect an existing system completion for this head/report (latest)
                existing_system = None
                try:
                    existing_system = (
                        await db.execute(
                            select(Completion)
                            .where(
                                Completion.report_id == str(head.report_id),
                                Completion.parent_id == str(head.id),
                                Completion.role == "system",
                            )
                            .order_by(Completion.created_at.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                except Exception:
                    existing_system = None

                p = case.prompt_json or {}
                prompt = PromptSchema(
                    content=p.get("content") or "",
                    widget_id=None,
                    step_id=None,
                    mentions=p.get("mentions"),
                    mode=p.get("mode"),
                    model_id=p.get("model_id"),
                    reasoning_effort=p.get("reasoning_effort"),
                )

                # Resolve models
                model = None
                if prompt.model_id:
                    try:
                        model = await self.completions.llm_service.get_model_by_id(db, organization, current_user, prompt.model_id)
                    except Exception:
                        model = None
                if not model:
                    model = await self.completions.llm_service.get_default_model_for_user(db, organization, current_user)
                if prompt.model_id:
                    small_model = await self.completions.llm_service.get_default_model(db, organization, current_user, is_small=True)
                    routing_meta = {}
                else:
                    report = await db.get(Report, str(head.report_id))
                    model, small_model, routing_meta = await self.completions._resolve_completion_models(
                        db, organization, current_user, report, None
                    )
                if not model:
                    # Cannot start - mark error
                    try:
                        r.status = "error"
                        r.failure_reason = "No default LLM model"
                        db.add(r)
                        await db.commit()
                    except Exception:
                        pass
                    continue

                # If an existing terminal system completion exists, evaluate immediately and emit update
                if existing_system and getattr(existing_system, "status", "") in {"success", "error", "stopped"}:
                    try:
                        # Evaluate and persist (same code path as the watcher)
                        async_session = create_async_session_factory()
                        async with async_session() as session:
                            status = await self._evaluate_report_result(
                                session,
                                run_id=str(run.id),
                                report_id=str(head.report_id),
                                organization=organization,
                                current_user=current_user,
                                org_settings=org_settings,
                                small_model=small_model,
                            )
                            row = await session.get(TestResult, str(r.id), populate_existing=True)
                            status = status or row.status
                        # Emit UI update to central queue
                        try:
                            payload = {
                                "result_id": str(r.id),
                                "status": status,
                                "result_json": row.result_json,
                            }
                            if row.failure_reason:
                                payload["failure_reason"] = row.failure_reason
                            await central_queue.put((str(r.id), SSEEvent(event="result.update", completion_id=str(existing_system.id), data=payload)))
                        except Exception:
                            pass
                    except Exception:
                        pass
                    # Proceed to next result
                    continue

                # If an existing in-progress system completion exists, emit started and skip new run
                if existing_system and getattr(existing_system, "status", "") == "in_progress":
                    try:
                        start_ev = SSEEvent(
                            event="completion.started",
                            completion_id=str(existing_system.id),
                            data={"result_id": str(r.id), "system_completion_id": str(existing_system.id), "head_completion_id": str(head.id)},
                        )
                        await central_queue.put((str(r.id), start_ev))
                    except Exception:
                        pass
                    # Do not start a duplicate agent; rely on the other runner
                    # to finish. Still watch it: if that runner is gone (e.g.
                    # a backend restart orphaned the completion), the watcher
                    # times out and errors the result instead of leaving the
                    # run in_progress forever.
                    watches.append({
                        "result_id": str(r.id),
                        "report_id": str(head.report_id),
                        "expected_turns": 1 + len(list(getattr(case, "additional_turns_json", None) or [])),
                    })
                    continue

                # Otherwise, create system completion linked to the existing head and start agent
                system_completion = Completion(
                    prompt=None,
                    completion={"content": ""},
                    model=model.model_id,
                    widget_id=head.widget_id,
                    report_id=head.report_id,
                    parent_id=head.id,
                    turn_index=head.turn_index + 1,
                    message_type="table",
                    role="system",
                    status="in_progress",
                )
                try:
                    db.add(system_completion)
                    await db.commit()
                    await db.refresh(system_completion)
                except Exception:
                    try:
                        await db.rollback()
                    except Exception:
                        pass
                    continue

                # Mark in_progress
                r.status = "in_progress"
                db.add(r)
                await db.commit()

                # Event queue per result
                eq = CompletionEventQueue()

                # Emit completion.started (with system id) to central queue
                try:
                    start_ev = SSEEvent(
                        event="completion.started",
                        completion_id=str(system_completion.id),
                        data={"result_id": str(r.id), "system_completion_id": str(system_completion.id), "head_completion_id": str(head.id)},
                    )
                    await central_queue.put((str(r.id), start_ev))
                except Exception:
                    pass

                # Start forwarder and runner. Per-result state is passed to
                # _execute_result_agent as plain ids — a closure over the loop
                # variables would late-bind (the task first runs at the loop's
                # next await, when r/head/system_completion already point at a
                # different result) and must not share this request's
                # session-bound ORM instances with concurrent tasks.
                asyncio.create_task(forward_events(str(r.id), eq))
                asyncio.create_task(self._execute_result_agent(
                    central_queue=central_queue,
                    eq=eq,
                    result_id=str(r.id),
                    run_id=str(run.id),
                    build_id=str(run.build_id) if run.build_id else None,
                    report_id=str(head.report_id),
                    head_id=str(head.id),
                    system_completion_id=str(system_completion.id),
                    case_id=str(r.case_id),
                    organization_id=str(organization.id),
                    user_id=str(current_user.id),
                    model_pk=str(model.id) if model else None,
                    small_model_pk=str(small_model.id) if small_model else None,
                    routing_meta=routing_meta,
                    prompt_mode=prompt.mode,
                ))
                watches.append({
                    "result_id": str(r.id),
                    "report_id": str(head.report_id),
                    "expected_turns": 1 + len(list(getattr(case, "additional_turns_json", None) or [])),
                })

            # Watchdog: every result this streamer started (or observed still
            # running) gets the same background finalizer the batch path arms.
            # A crashed agent or a closed browser tab can no longer leave the
            # run in_progress forever — _watch_case times out, marks the
            # result errored, and _finalize_run_if_done stamps the run.
            if watches:
                asyncio.create_task(self._watch_and_finalize(
                    run_id=str(run.id),
                    organization_id=str(organization.id),
                    user_id=str(current_user.id),
                    watches=watches,
                ))

        async def streamer():
            # Emit run.started
            start_payload = {
                "run_id": str(run.id),
                "results": [{"result_id": str(r.id), "report_id": str(r.report_id)} for r in results],
            }
            yield format_sse_event(SSEEvent(event="run.started", completion_id=str(run.id), data=start_payload))

            # Central queue for multiplexed events
            central_queue: "asyncio.Queue[tuple[str, SSEEvent]]" = asyncio.Queue()
            if run.requested_by_user_id == str(current_user.id):
                await start_pending_with_queues(central_queue)

            # Track terminal state based on completion.finished/error
            terminal = {"pass", "fail", "error", "stopped", "success"}
            finished: set[str] = set()
            # Seed finished with any results already in a terminal state
            try:
                for r in results:
                    if getattr(r, "status", "") in terminal:
                        finished.add(str(r.id))
            except Exception:
                pass
            total = len(results)
            # Emit loop: forward completion events and also mirror to result.update when status changes
            terminal = {"pass", "fail", "error", "stopped", "success"}
            import time as _time
            last_db_poll = 0.0
            while True:
                # Prefer event-driven; also periodically emit status updates
                try:
                    res_id, ev = await asyncio.wait_for(central_queue.get(), timeout=0.5)
                    # Forward completion.* events
                    yield format_sse_event(ev)
                    # A result is finished only when a terminal result.update
                    # arrives. completion.finished/error only says the agent
                    # loop is done — the evaluator still has to commit
                    # persist_result_json before the TestResult leaves
                    # in_progress. Closing the stream earlier would tear
                    # down the event loop under TestClient and leave the
                    # result permanently in_progress.
                    if ev.event == "result.update":
                        try:
                            st = None
                            if isinstance(ev.data, dict):
                                st = ev.data.get("status")
                            if st in terminal:
                                finished.add(res_id)
                        except Exception:
                            pass
                    if len(finished) >= total:
                        try:
                            finalized = await self._finalize_run_if_done(db, str(run.id))
                            await db.refresh(run)
                            if finalized is not None and getattr(finalized, "wake_on_finish", False):
                                # e.g. a wake-armed run adopted via dedupe but
                                # driven to completion by this streamer.
                                self._schedule_eval_wake(str(run.id))
                        except Exception:
                            pass
                        yield format_sse_event(SSEEvent(event="run.finished", completion_id=str(run.id), data={"run_id": str(run.id), "status": run.status}))
                        break
                except asyncio.TimeoutError:
                    # Periodic DB status diff: the background finalizer (or
                    # another worker) may persist results this streamer never
                    # sees as events — poll every ~2s so live clients still
                    # observe those transitions and the stream terminates.
                    now = _time.monotonic()
                    if now - last_db_poll < 2.0:
                        continue
                    last_db_poll = now
                    try:
                        res_ref = await db.execute(
                            select(TestResult).where(TestResult.run_id == str(run.id)).execution_options(populate_existing=True)
                        )
                        for row in res_ref.scalars().all():
                            rid = str(row.id)
                            st = getattr(row, "status", "")
                            if result_id_to_status.get(rid) == st:
                                continue
                            result_id_to_status[rid] = st
                            payload: dict = {"result_id": rid, "status": st}
                            if st in terminal:
                                finished.add(rid)
                                rj = getattr(row, "result_json", None)
                                if isinstance(rj, dict) and rj:
                                    payload["result_json"] = rj
                                if getattr(row, "failure_reason", None):
                                    payload["failure_reason"] = row.failure_reason
                            yield format_sse_event(SSEEvent(event="result.update", completion_id=str(run.id), data=payload))
                        if len(finished) >= total:
                            try:
                                finalized = await self._finalize_run_if_done(db, str(run.id))
                                await db.refresh(run)
                                if finalized is not None and getattr(finalized, "wake_on_finish", False):
                                    self._schedule_eval_wake(str(run.id))
                            except Exception:
                                pass
                            yield format_sse_event(SSEEvent(event="run.finished", completion_id=str(run.id), data={"run_id": str(run.id), "status": run.status}))
                            break
                    except Exception:
                        pass

        return StreamingResponse(streamer(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        })


