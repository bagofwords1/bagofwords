"""List Eval Suites Tool — the shelves eval cases can be filed on.

Training mode. Before this, a chat had no way to see suites at all: it learned
a suite's id only from a ``search_evals`` hit on a case already inside it, so
an empty or newly created suite could not be named as a destination, and "move
these evals to the Revenue suite" had nothing to resolve "Revenue" against.

Visibility follows ``GET /api/tests/suites``: suite NAMES are visible to anyone
on the eval surface (they disclose nothing), folder-owned suites are left out
(they keep their own routing cases and are never a move destination), and the
per-suite COUNTS include only cases the caller may see — an unfiltered count
would tell a single-agent manager how many evals exist for agents they cannot
see.
"""
from typing import Any, AsyncIterator, Dict, Type
import logging

from pydantic import BaseModel
from sqlalchemy import or_, select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.list_eval_suites import (
    ListEvalSuitesInput,
    ListEvalSuitesItem,
    ListEvalSuitesOutput,
)
from app.core.eval_scope import eval_authority, hidden_suite_ids
from app.models.data_source import DataSource
from app.models.folder import Folder
from app.models.eval import TEST_CASE_STATUS_DRAFT, TestCase, TestSuite

logger = logging.getLogger(__name__)


class ListEvalSuitesTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="list_eval_suites",
            description=(
                "RESEARCH: List eval suites (the groups eval cases are filed in) with "
                "id, name, home agent and case count — including empty suites. Use it "
                "to find the destination before move_evals, or to answer 'which suites "
                "do we have'."
            ),
            category="research",
            version="1.0.0",
            input_schema=ListEvalSuitesInput.model_json_schema(),
            output_schema=ListEvalSuitesOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=15,
            idempotent=True,
            required_permissions=["manage_evals"],
            tags=["eval", "suite", "search"],
            allowed_modes=["training"],
            examples=[
                {"input": {}, "description": "All suites"},
                {"input": {"query": "revenue"}, "description": "Find a suite by name"},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ListEvalSuitesInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ListEvalSuitesOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            data = ListEvalSuitesInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={"query": data.query})

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        report = runtime_ctx.get("report")
        if not all([db, organization, user]):
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": "Missing required runtime context (db, organization, user)", "code": "MISSING_CONTEXT"},
            )
            return

        try:
            authority = await eval_authority(db, str(user.id), str(organization.id))
            if not authority.any:
                yield ToolErrorEvent(
                    type="tool.error",
                    payload={"error": "Missing manage_evals permission", "code": "PERMISSION_DENIED"},
                )
                return

            stmt = select(TestSuite).where(
                TestSuite.organization_id == str(organization.id), TestSuite.deleted_at.is_(None),
                or_(TestSuite.owner_folder_id.is_(None), TestSuite.owner_folder_id.in_(authority.folder_ids)))
            hidden = await hidden_suite_ids(db, str(organization.id), authority.unscoped, set(authority.agent_ids))
            if hidden:
                stmt = stmt.where(TestSuite.id.notin_(hidden))
            from app.services.folder_service import load_report_folders, with_subfolders
            session_folders = await with_subfolders(db, await load_report_folders(db, report)) if report is not None else []
            if data.data_source_id:
                stmt = stmt.where(or_(
                    TestSuite.data_source_id == str(data.data_source_id),
                    TestSuite.data_source_id.is_(None) & TestSuite.owner_folder_id.is_(None),
                    TestSuite.owner_folder_id.in_(session_folders),
                ))
            if data.query and data.query.strip():
                like = f"%{data.query.strip()}%"
                stmt = stmt.where(or_(TestSuite.name.ilike(like), TestSuite.description.ilike(like)))
            suites = list((await db.execute(stmt.order_by(TestSuite.created_at.desc()))).scalars().all())

            # Suites homed on this session's agents first, then org-wide, then
            # the rest — the likely destinations at the top of a long list.
            session_ids = set()
            if report is not None:
                try:
                    session_ids = {str(ds.id) for ds in (report.data_sources or [])}
                except Exception:
                    session_ids = set()

            def _rank(s):
                home = str(s.data_source_id) if s.data_source_id else None
                if s.owner_folder_id:
                    return 0 if s.owner_folder_id in session_folders else 2
                return 0 if home and home in session_ids else (1 if home is None else 2)

            suites.sort(key=_rank)
            total = len(suites)
            suites = suites[: data.limit]

            owners = {str(s.id): s.owner_folder_id for s in suites}
            counts: Dict[str, list] = {str(s.id): [0, 0] for s in suites}
            if suites:
                cases = (await db.execute(
                    select(TestCase)
                    .where(TestCase.suite_id.in_(list(counts)))
                    .where(TestCase.deleted_at.is_(None))
                )).scalars().all()
                for case in cases:
                    if not authority.may_use(case, owners[str(case.suite_id)]):
                        continue
                    c = counts[str(case.suite_id)]
                    c[0] += 1
                    if case.status == TEST_CASE_STATUS_DRAFT:
                        c[1] += 1

            home_ids = {str(s.data_source_id) for s in suites if s.data_source_id}
            names: Dict[str, str] = {}
            if home_ids:
                rows = (await db.execute(
                    select(DataSource.id, DataSource.name).where(DataSource.id.in_(list(home_ids)))
                )).all()
                names = {str(i): n for i, n in rows}

            folders = {str(i): n for i, n in (await db.execute(
                select(Folder.id, Folder.name).where(Folder.id.in_({o for o in owners.values() if o})))).all()}
            items = [
                ListEvalSuitesItem(
                    id=str(s.id),
                    name=s.name,
                    description=s.description,
                    home_agent_id=str(s.data_source_id) if s.data_source_id else None,
                    home_agent_name=names.get(str(s.data_source_id)) if s.data_source_id else None,
                    folder_id=s.owner_folder_id,
                    folder_name=folders.get(str(s.owner_folder_id)) if s.owner_folder_id else None,
                    case_count=counts[str(s.id)][0],
                    draft_count=counts[str(s.id)][1],
                )
                for s in suites
            ]
            output = ListEvalSuitesOutput(
                success=True, items=items, total=total,
                message=f"{total} suite(s)" + (f", showing {len(items)}" if total > len(items) else ""),
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": output.model_dump(),
                    "observation": {
                        "summary": output.message,
                        "artifacts": [{"type": "eval_suite", "id": i.id, "name": i.name} for i in items],
                    },
                },
            )
        except Exception as e:
            logger.exception(f"list_eval_suites failed: {e}")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"List failed: {e}", "code": "LIST_FAILED"})
