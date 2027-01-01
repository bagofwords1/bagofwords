"""Get Eval Run Tool — read one TestRun's status and per-case results.

The detail half of the eval-read pair. Idempotent snapshot: safe to call
while a run is executing (compare finished/total across calls) and after
it finishes. With ``compare_to_previous=true`` it also diffs against the
most recent prior terminal run sharing at least one case — the one-call
answer to "did my instruction change fix it?".
"""
from typing import Any, AsyncIterator, Dict, Type
import logging

from pydantic import BaseModel
from sqlalchemy import select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)
from app.ai.tools.schemas.get_eval_run import (
    EvalCaseDetail,
    GetEvalRunInput,
    GetEvalRunOutput,
)
from app.ai.tools.eval_result_view import (
    derive_failure_reason,
    prompt_text,
    rule_results_view,
    rules_view,
)
from app.ai.tools.implementations.get_eval_runs import _iso, run_counts
from app.core.permission_resolver import resolve_permissions
from app.core.eval_scope import (
    eval_agent_scope, holds_any_eval_authority, can_view_case,
)
from app.models.eval import TestCase, TestResult, TestRun, TestSuite

logger = logging.getLogger(__name__)


class GetEvalRunTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="get_eval_run",
            description=(
                "RESEARCH: Read one eval TestRun in detail. Per case you get the "
                "replay prompt, the expectation rules, and the per-rule verdicts "
                "(judge messages, expected vs. actual) — so you can see WHY a "
                "case failed, not just that it did. failure_reason is derived "
                "from the failing rules when no explicit reason was stored. Safe "
                "while the run is still executing (live snapshot). "
                "compare_to_previous=true adds fixed/regressed flips vs. the "
                "previous comparable run; include_transcript=true attaches the "
                "agent transcript for failed cases. Find run ids with "
                "get_eval_runs or from run_eval's output."
            ),
            category="research",
            version="1.1.0",
            input_schema=GetEvalRunInput.model_json_schema(),
            output_schema=GetEvalRunOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=30,
            idempotent=True,
            required_permissions=["manage_evals"],
            tags=["eval", "run", "read"],
            allowed_modes=["training"],
            examples=[
                {
                    "input": {"run_id": "<run-uuid>"},
                    "description": "Read results (or live progress) of a run",
                },
                {
                    "input": {"run_id": "<run-uuid>", "compare_to_previous": True},
                    "description": "Did the new instruction build fix the failing cases?",
                },
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return GetEvalRunInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return GetEvalRunOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = GetEvalRunInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"},
            )
            return

        yield ToolStartEvent(
            type="tool.start",
            payload={"run_id": data.run_id, "compare_to_previous": data.compare_to_previous},
        )

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        if not all([db, organization, user]):
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": "Missing required runtime context (db, organization, user)", "code": "MISSING_CONTEXT"},
            )
            return

        try:
            await resolve_permissions(db, str(user.id), str(organization.id))
            # Admission only: org-level OR a grant on at least one agent, the
            # same test the routes apply. Testing has_org_permission alone
            # denied every per-agent eval manager — while the tool catalog,
            # which does resolve per-agent grants, still offered them the tool.
            # An agent owner in training mode was handed a tool that could only
            # fail. What they may then see is decided per case below.
            _unscoped, _agent_ids = await eval_agent_scope(
                db, str(user.id), str(organization.id)
            )
            if not holds_any_eval_authority(_unscoped, _agent_ids):
                yield ToolErrorEvent(
                    type="tool.error",
                    payload={"error": "Missing manage_evals permission", "code": "PERMISSION_DENIED"},
                )
                return

            run = (
                await db.execute(
                    select(TestRun).where(TestRun.id == str(data.run_id)).execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            in_org = False
            if run is not None:
                sids = [s for s in (run.suite_ids or "").split(",") if s]
                if sids:
                    in_org = (
                        await db.execute(
                            select(TestSuite.id)
                            .where(TestSuite.id == sids[0])
                            .where(TestSuite.organization_id == str(organization.id))
                        )
                    ).first() is not None
            if run is not None and in_org and not _unscoped:
                # Same union rule as the HTTP route: not readable reads as not
                # found, so another agent's run stays unobservable.
                _res = (await db.execute(
                    select(TestResult.case_id).where(TestResult.run_id == str(run.id))
                )).scalars().all()
                _cases = (await db.execute(
                    select(TestCase).where(TestCase.id.in_([str(c) for c in _res] or [""]))
                )).scalars().all()
                if not _cases or not all(
                    can_view_case(c, _unscoped, _agent_ids) for c in _cases
                ):
                    in_org = False
            if run is None or not in_org:
                output = GetEvalRunOutput(
                    success=False,
                    rejected_reason="run_not_found",
                    message=f"Run {data.run_id} not found in this organization.",
                )
                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": output.model_dump(),
                        "observation": {"summary": output.message, "artifacts": []},
                    },
                )
                return

            rows = (
                await db.execute(
                    select(TestResult, TestCase.name, TestCase.prompt_json)
                    .join(TestCase, TestCase.id == TestResult.case_id)
                    .where(TestResult.run_id == str(run.id))
                    .execution_options(populate_existing=True)
                )
            ).all()

            results: list[EvalCaseDetail] = []
            for r, name, prompt_json in rows:
                rj = getattr(r, "result_json", None)
                if not isinstance(rj, dict):
                    rj = {}
                results.append(
                    EvalCaseDetail(
                        case_id=str(r.case_id),
                        case_name=name,
                        status=r.status,
                        failure_reason=derive_failure_reason(
                            r.status, getattr(r, "failure_reason", None), rj
                        ),
                        prompt=prompt_text(prompt_json),
                        rules=rules_view(rj),
                        rule_results=rule_results_view(rj),
                    )
                )

            # Optional: attach the agent transcript for failed cases only
            # (bounded; off by default). Uses the same builder the run detail
            # page and the agent's own context use.
            if data.include_transcript:
                from app.services.test_run_service import TestRunService

                trs = TestRunService()
                failed_result_ids = {
                    str(r.id) for r, _, _ in rows if r.status in ("fail", "error")
                }
                detail_by_case = {d.case_id: d for d in results}
                for r, _name, _pj in rows:
                    if str(r.id) not in failed_result_ids:
                        continue
                    try:
                        transcript = await trs.get_result_transcript(
                            db, organization, user, str(r.id), max_messages=30
                        )
                        d = detail_by_case.get(str(r.case_id))
                        if d is not None and transcript:
                            d.transcript = transcript[-4000:]
                    except Exception as te:
                        logger.warning(f"get_eval_run transcript for {r.id} failed: {te}")

            counts = run_counts(run, [r for r, _, _ in rows])

            compare = None
            if data.compare_to_previous:
                from app.services.test_run_service import TestRunService

                cmp_full = await TestRunService().compare_runs(
                    db, str(organization.id), user, str(run.id)
                )
                if cmp_full.get("against_run"):
                    flips = [c for c in cmp_full.get("cases", []) if c.get("flip") != "same"]
                    compare = {
                        "against_run": cmp_full["against_run"],
                        "summary": cmp_full.get("summary"),
                        "flips": flips,
                    }

            # Lead the observation summary with the first failing case's reason
            # so the digest that lands in conversation history is actionable.
            first_fail = next((d for d in results if d.status in ("fail", "error")), None)
            summary = (
                f"Run {run.status}: {counts['passed']}/{counts['total']} passed, "
                f"{counts['failed']} failed, {counts['errors']} errored ({counts['finished']}/{counts['total']} finished)"
            )
            if first_fail is not None and first_fail.failure_reason:
                summary += f" — {first_fail.case_name or first_fail.case_id}: {first_fail.failure_reason[:160]}"

            output = GetEvalRunOutput(
                success=True,
                run_id=str(run.id),
                title=run.title,
                status=run.status,
                trigger_reason=run.trigger_reason,
                build_number=getattr(run, "build_number", None),
                started_at=_iso(run.started_at),
                finished_at=_iso(run.finished_at),
                results=results,
                compare=compare,
                message=summary,
                **counts,
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": output.model_dump(),
                    "observation": {
                        "summary": output.message,
                        "artifacts": [
                            {
                                "type": "eval_run",
                                "run_id": str(run.id),
                                "status": run.status,
                                "total": counts["total"],
                                "passed": counts["passed"],
                                "failed": counts["failed"],
                                "errors": counts["errors"],
                            }
                        ],
                    },
                },
            )
        except Exception as e:
            logger.exception(f"get_eval_run failed: {e}")
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Read failed: {e}", "code": "READ_FAILED"},
            )
