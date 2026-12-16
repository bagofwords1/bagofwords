"""Move Evals Tool — file one or more eval cases into a suite.

Training mode, like ``edit_eval``. ``edit_eval`` could already move ONE case by
suite id, but a chat could not use it in practice: nothing listed suites, so
the agent had no id for "the Revenue suite" (see ``list_eval_suites``), and a
batch ("move all the churn evals to Retention") took one call per case. This
tool takes many cases and a suite id or name, and can create the suite when the
user asked for a new one.

Every move goes through ``app.services.eval_suite_moves.move_case`` — the same
``TestCaseService.update_case`` the HTTP route runs — so chat and API refuse
the same things (folder suites, cases on agents you don't manage). A refusal is
per case: the others still move, and the output says which and why.
"""
from typing import Any, AsyncIterator, Dict, Type
import logging

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.move_evals import (
    MoveEvalsCandidate,
    MoveEvalsInput,
    MoveEvalsOutput,
    MoveEvalsRejected,
)
from app.core.eval_scope import eval_agent_scope, holds_any_eval_authority
from app.services.eval_suite_moves import (
    can_create_suite,
    common_home_agent,
    load_cases,
    move_case,
    resolve_target_suite,
)

logger = logging.getLogger(__name__)


class MoveEvalsTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="move_evals",
            description=(
                "ACTION: Move one or more eval cases into a suite, by suite_id or "
                "suite_name (find suites with list_eval_suites, cases with "
                "search_evals). Set create_if_missing with suite_name only when the "
                "user asked for a new suite. Moving never changes what a case tests "
                "or which agents it targets. Cases that cannot move are reported "
                "per case; the rest still move."
            ),
            category="action",
            version="1.0.0",
            input_schema=MoveEvalsInput.model_json_schema(),
            output_schema=MoveEvalsOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=30,
            idempotent=True,
            required_permissions=["manage_evals"],
            tags=["eval", "suite", "edit"],
            allowed_modes=["training"],
            examples=[
                {
                    "input": {"case_ids": ["<case-1>", "<case-2>"], "suite_name": "Revenue"},
                    "description": "File two cases into the Revenue suite",
                },
                {
                    "input": {"case_ids": ["<case-1>"], "suite_name": "Churn", "create_if_missing": True},
                    "description": "Create a Churn suite (user asked) and move a case into it",
                },
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return MoveEvalsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return MoveEvalsOutput

    @staticmethod
    def _end(output: MoveEvalsOutput) -> ToolEndEvent:
        return ToolEndEvent(
            type="tool.end",
            payload={
                "output": output.model_dump(),
                "observation": {
                    "summary": output.message,
                    "artifacts": [
                        {"type": "eval_case", "id": cid, "suite_id": output.suite_id} for cid in output.moved
                    ],
                },
            },
        )

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            data = MoveEvalsInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(
            type="tool.start",
            payload={"case_count": len(data.case_ids), "suite_id": data.suite_id, "suite_name": data.suite_name},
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

        org_id = str(organization.id)
        try:
            unscoped, agent_ids = await eval_agent_scope(db, str(user.id), org_id)
            if not holds_any_eval_authority(unscoped, agent_ids):
                yield ToolErrorEvent(
                    type="tool.error",
                    payload={"error": "Missing manage_evals permission", "code": "PERMISSION_DENIED"},
                )
                return

            cases = await load_cases(db, org_id, data.case_ids)
            rejected = [
                MoveEvalsRejected(case_id=cid, reason="case_not_found", message="No such eval case in this organization.")
                for cid in data.case_ids if cid not in cases
            ]

            created = False
            res = await resolve_target_suite(db, org_id, suite_id=data.suite_id, suite_name=data.suite_name)
            target = res.suite
            if target is None and res.reason == "suite_not_found" and data.create_if_missing:
                home = common_home_agent(list(cases.values()))
                if not await can_create_suite(db, str(user.id), org_id, home):
                    yield self._end(MoveEvalsOutput(
                        success=False, rejected_reason="permission_denied", rejected=rejected,
                        message=(
                            "Creating an org-wide suite needs org-level manage_evals."
                            if home is None else "Missing manage_evals on the suite's home agent."
                        ),
                    ))
                    return
                from app.services.test_suite_service import TestSuiteService

                target = await TestSuiteService().create_suite(
                    db, org_id, user, data.suite_name.strip(), None, data_source_id=home,
                )
                created = True

            if target is None:
                yield self._end(MoveEvalsOutput(
                    success=False,
                    rejected_reason=res.reason,
                    message=res.message,
                    rejected=rejected,
                    candidates=[
                        MoveEvalsCandidate(
                            id=str(s.id), name=s.name,
                            home_agent_id=str(s.data_source_id) if s.data_source_id else None,
                        )
                        for s in res.candidates
                    ],
                ))
                return

            moved, unchanged = [], []
            for cid in data.case_ids:
                case = cases.get(cid)
                if case is None:
                    continue
                outcome = await move_case(db, organization, user, case, target)
                if not outcome.ok:
                    rejected.append(MoveEvalsRejected(
                        case_id=cid, case_name=outcome.case_name, reason=outcome.reason or "refused",
                        message=outcome.message,
                    ))
                elif outcome.changed:
                    moved.append(cid)
                else:
                    unchanged.append(cid)

            parts = [f"Moved {len(moved)} case(s) to '{target.name}'" + (" (new suite)" if created else "")]
            if unchanged:
                parts.append(f"{len(unchanged)} already there")
            if rejected:
                parts.append(f"{len(rejected)} not moved")
            yield self._end(MoveEvalsOutput(
                success=bool(moved or unchanged),
                suite_id=str(target.id),
                suite_name=target.name,
                created_suite=created,
                moved=moved,
                unchanged=unchanged,
                rejected=rejected,
                rejected_reason=None if (moved or unchanged) else "nothing_moved",
                message="; ".join(parts) + ".",
            ))
        except Exception as e:
            logger.exception(f"move_evals failed: {e}")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Move failed: {e}", "code": "MOVE_FAILED"})
