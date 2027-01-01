from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from typing import List, Optional, Sequence
from datetime import datetime
from fastapi import HTTPException

from app.models.eval import (
    TestCase,
    TestSuite,
    TEST_CASE_STATUSES,
    DEFAULT_DRAFTS_SUITE_NAME,
)
from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.core.eval_scope import agent_scope_clause, can_use_suite, eval_agent_scope
from app.errors import AppError, ErrorCode
from app.services.eval_case_validation import (
    require_known_agents, require_known_model, require_prompt, require_valid_rules, require_viewable_files,
)
from app.services.folder_knowledge import require_suite_placement_edit


class TestCaseService:
    async def _get_suite(self, db: AsyncSession, organization_id: str, current_user, suite_id: str) -> TestSuite:
        res = await db.execute(
            select(TestSuite)
            .where(TestSuite.id == suite_id, TestSuite.organization_id == str(organization_id))
            .where(TestSuite.deleted_at.is_(None))
        )
        suite = res.scalar_one_or_none()
        if not suite:
            raise HTTPException(status_code=404, detail="Test suite not found")
        if suite.owner_folder_id:
            from app.core.permission_resolver import resolve_permissions
            rights = await resolve_permissions(db, current_user.id, organization_id)
            if not rights.has_resource_permission("folder", suite.owner_folder_id, "manage_evals"):
                raise HTTPException(404, "Test suite not found")
        return suite

    async def _require_suite_use(self, db: AsyncSession, organization_id: str, user, suite: TestSuite) -> None:
        """Filing into a suite: the same rule for the API and the chat tools."""
        await require_suite_placement_edit(db, organization_id, user, suite.id)
        if not can_use_suite(suite, *await eval_agent_scope(db, str(user.id), str(organization_id))):
            raise AppError.forbidden(
                ErrorCode.TEST_SUITE_NOT_YOURS, "This suite belongs to an agent you can't manage evals for.")

    async def _require_valid_prompt(self, db: AsyncSession, organization_id: str, user, prompt: dict, stored: Optional[dict] = None) -> None:
        from app.models.organization import Organization
        from app.services.test_run_service import prompt_file_ids

        require_prompt(prompt)
        stored = stored or {}
        if prompt.get("model_id") != stored.get("model_id"):
            await require_known_model(db, organization_id, prompt.get("model_id"))
        added = [f for f in prompt_file_ids(prompt) if f not in prompt_file_ids(stored)]
        if added:
            await require_viewable_files(db, await db.get(Organization, str(organization_id)), user, added)

    async def check_changes(self, db: AsyncSession, organization_id: str, user, case: TestCase, prompt_json, expectations_json) -> None:
        """Refuse a prompt or rules the case couldn't run with."""
        if prompt_json is not None:
            await self._require_valid_prompt(db, organization_id, user, prompt_json, case.prompt_json)
        if expectations_json is not None:
            require_valid_rules(expectations_json, stored=case.expectations_json or {})

    async def create_case(self, db: AsyncSession, organization_id: str, current_user, suite_id: str, name: str, prompt_json: dict, expectations_json, data_source_ids_json: Optional[list] = None, **columns) -> TestCase:
        """``columns``: further columns a chat tool sets (status, tags, source)."""
        suite = await self._get_suite(db, organization_id, current_user, suite_id)
        await self._require_suite_use(db, organization_id, current_user, suite)
        await self._require_valid_prompt(db, organization_id, current_user, prompt_json)
        require_valid_rules(expectations_json)
        await require_known_agents(db, organization_id, data_source_ids_json)
        # Coerce Pydantic models to plain dicts for JSON column storage
        if hasattr(expectations_json, "model_dump"):
            try:
                expectations_json = expectations_json.model_dump()
            except Exception:
                expectations_json = dict(expectations_json)
        tc = TestCase(
            suite_id=str(suite_id),
            name=(name or "").strip() or str(prompt_json.get("content") or prompt_json.get("text")).strip()[:60],
            prompt_json=prompt_json,
            expectations_json=expectations_json or {},
            data_source_ids_json=data_source_ids_json or [],
            **columns,
        )
        db.add(tc)
        await db.commit()
        await db.refresh(tc)
        return tc

    async def get_case(self, db: AsyncSession, organization_id: str, current_user, case_id: str) -> TestCase:
        res = await db.execute(
            select(TestCase)
            .where(TestCase.id == case_id)
            .where(TestCase.deleted_at.is_(None))
        )
        case = res.scalar_one_or_none()
        if not case:
            raise HTTPException(status_code=404, detail="Test case not found")
        # ensure org
        await self._get_suite(db, organization_id, current_user, str(case.suite_id))
        # Enrich with derived model summary for UI fallbacks
        try:
            model_ref = None
            pj = case.prompt_json or {}
            model_ref = str(pj.get("model_id") or "")
            if model_ref:
                q = (
                    select(LLMModel, LLMProvider)
                    .join(LLMModel.provider)
                    .where(LLMModel.organization_id == str(organization_id))
                    .where(or_(LLMModel.id == model_ref, LLMModel.model_id == model_ref))
                )
                res2 = await db.execute(q)
                row = res2.first()
                if row:
                    model, provider = row
                    setattr(case, "model_summary", {
                        "id": str(model.id),
                        "model_id": model.model_id,
                        "name": model.name,
                        "provider_name": provider.name,
                        "provider_type": provider.provider_type
                    })
        except Exception:
            # Best-effort enrichment; ignore failures
            pass
        case.prompt_files = await self.prompt_files(db, organization_id, case.prompt_json)
        return case

    @staticmethod
    async def prompt_files(db: AsyncSession, organization_id: str, prompt_json) -> List[dict]:
        """The files attached to a case's prompt, in order, with their names."""
        from app.models.file import File
        from app.services.test_run_service import prompt_file_ids

        ids = prompt_file_ids(prompt_json)
        if not ids:
            return []
        names = dict((await db.execute(select(File.id, File.filename).where(
            File.id.in_(ids), File.organization_id == str(organization_id)))).all())
        return [{"id": i, "filename": names[i]} for i in ids if i in names]

    async def list_cases(self, db: AsyncSession, organization_id: str, current_user, suite_id: str) -> List[TestCase]:
        await self._get_suite(db, organization_id, current_user, suite_id)
        res = await db.execute(
            select(TestCase)
            .where(TestCase.suite_id == str(suite_id))
            .where(TestCase.deleted_at.is_(None))
            .order_by(TestCase.created_at.asc())
        )
        return res.scalars().all()

    async def update_case(self, db: AsyncSession, organization_id: str, current_user, case_id: str, name: Optional[str], prompt_json: Optional[dict], expectations_json, data_source_ids_json: Optional[list], suite_id: Optional[str] = None) -> TestCase:
        case = await self.get_case(db, organization_id, current_user, case_id)
        await require_suite_placement_edit(db, organization_id, current_user, case.suite_id)
        # Every check before the first change: a refused save changes nothing.
        await self.check_changes(db, organization_id, current_user, case, prompt_json, expectations_json)
        if data_source_ids_json is not None:
            await require_known_agents(
                db, organization_id, [a for a in data_source_ids_json if a not in (case.data_source_ids_json or [])])
        if suite_id is not None and str(suite_id) != str(case.suite_id):
            # Resolve through the org-scoped lookup so a case cannot be filed
            # into another organization's suite.
            target = (await db.execute(
                select(TestSuite).where(
                    TestSuite.id == str(suite_id),
                    TestSuite.organization_id == str(organization_id),
                    TestSuite.deleted_at.is_(None),
                )
            )).scalar_one_or_none()
            if target is None:
                raise HTTPException(status_code=404, detail="Test suite not found")
            source = await self._get_suite(db, organization_id, current_user, str(case.suite_id))
            if source.owner_folder_id or target.owner_folder_id:
                raise HTTPException(409, "Folder routing cases retain their owning suite")
            await self._require_suite_use(db, organization_id, current_user, target)
            case.suite_id = str(target.id)
        if name is not None and name.strip():
            case.name = name.strip()
        if prompt_json is not None:
            case.prompt_json = prompt_json
        if expectations_json is not None:
            if hasattr(expectations_json, "model_dump"):
                try:
                    expectations_json = expectations_json.model_dump()
                except Exception:
                    expectations_json = dict(expectations_json)
            case.expectations_json = expectations_json
        if data_source_ids_json is not None:
            case.data_source_ids_json = data_source_ids_json
        db.add(case)
        await db.commit()
        await db.refresh(case)
        return case

    async def update_case_status(
        self,
        db: AsyncSession,
        organization_id: str,
        current_user,
        case_id: str,
        status: str,
    ) -> TestCase:
        """Promote a draft to active or archive any case. Org-scoped via the
        suite check inside ``get_case``.
        """
        if status not in TEST_CASE_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status. Allowed: {sorted(TEST_CASE_STATUSES)}",
            )
        case = await self.get_case(db, organization_id, current_user, case_id)
        await require_suite_placement_edit(db, organization_id, current_user, case.suite_id)
        case.status = status
        db.add(case)
        await db.commit()
        await db.refresh(case)
        return case

    async def get_or_create_drafts_suite(
        self,
        db: AsyncSession,
        organization_id: str,
        suite_name: str = DEFAULT_DRAFTS_SUITE_NAME,
        data_source_id: str | None = None,
        folder_id: str | None = None,
    ) -> TestSuite:
        """Find-or-create a default drafts suite.

        With ``data_source_id`` this is that AGENT's drafts bucket; without it,
        the org-wide one. Per-agent buckets exist because a single shared Drafts
        collects every agent's auto-drafted cases, which in a large org is both
        an unusable pile and — since running a suite needs authority over every
        case in it — a suite nobody but an org admin can run.

        Created LAZILY, on the first case that needs it. Creating one per agent
        up front would put an empty folder per agent in every suite list, which
        in an org with thousands of agents is worse than the problem.

        Idempotent at the service layer — there is no DB unique constraint on
        ``(organization_id, data_source_id, name)``, but in steady state there
        is at most one row per (org, agent).
        """
        if folder_id:
            from app.models.folder import Folder
            from sqlalchemy import update
            await db.execute(update(Folder).where(Folder.id == folder_id, Folder.organization_id == organization_id)
                             .values(updated_at=Folder.updated_at))
        stmt = (
            select(TestSuite)
            .where(TestSuite.organization_id == str(organization_id))
            .where(TestSuite.name == suite_name, TestSuite.owner_folder_id == folder_id)
            .where(TestSuite.deleted_at.is_(None))
            .where(
                TestSuite.data_source_id == str(data_source_id)
                if data_source_id
                else TestSuite.data_source_id.is_(None)
            )
            .order_by(TestSuite.created_at.asc())
            .limit(1)
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            return existing

        suite = TestSuite(
            organization_id=str(organization_id),
            name=suite_name, owner_folder_id=folder_id,
            data_source_id=str(data_source_id) if data_source_id else None,
            description=(
                "Default bucket for auto-drafted and unscoped eval cases. "
                "Drafts here are excluded from scheduled runs — promote to "
                "active to include them."
            ),
        )
        db.add(suite)
        if folder_id:
            from app.models.folder import folder_eval_suites
            await db.flush()
            await db.execute(folder_eval_suites.insert().values(folder_id=folder_id, suite_id=suite.id))
        await db.commit()
        await db.refresh(suite)
        return suite

    async def delete_case(self, db: AsyncSession, organization_id: str, current_user, case_id: str) -> None:
        # Soft delete: TestResult rows keep case_id as an FK target, so a
        # hard DELETE fails with a foreign-key violation once the case has
        # been part of any run.
        case = await self.get_case(db, organization_id, current_user, case_id)
        await require_suite_placement_edit(db, organization_id, current_user, case.suite_id)
        case.deleted_at = datetime.utcnow()
        db.add(case)
        await db.commit()

    async def list_cases_multi(
        self,
        db: AsyncSession,
        organization_id: str,
        current_user,
        suite_ids: Optional[Sequence[str]] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 50,
        data_source_id: Optional[str] = None,
        scope: Optional[str] = None,
        case_filter=None,
        case_clause=None,
    ) -> List[TestCase]:
        """List cases across suites with optional filters. Joins through TestSuite to enforce org scope.

        Searching matches against TestCase.name and a coarse string match on
        prompt_json (DB-dependent JSON LIKE behavior).

        ``data_source_id`` / ``scope`` narrow to one agent BEFORE the limit is
        applied, so the page is that agent's newest cases rather than the org's
        newest cases that happen to include it. ``case_filter`` (what the
        caller may see) applies before the limit too, for the same reason;
        ``case_clause`` leaves out in SQL most of what it would refuse.
        """
        # Ensure suites belong to org when filtering
        if suite_ids:
            # Validate all suites
            for sid in suite_ids:
                await self._get_suite(db, organization_id, current_user, str(sid))
        # Base: suites in org
        from sqlalchemy import cast, String
        stmt = select(TestCase).join(TestSuite, TestCase.suite_id == TestSuite.id).where(
            TestSuite.organization_id == str(organization_id),
            TestCase.deleted_at.is_(None),
        )
        if suite_ids:
            stmt = stmt.where(TestCase.suite_id.in_([str(s) for s in suite_ids]))
        else:
            # Folder routing cases are listed through their permission-checked folder.
            stmt = stmt.where(TestSuite.owner_folder_id.is_(None))
        if search:
            like = f"%{search}%"
            # Coarse match on prompt_json string representation; portable enough for SQLite/postgres
            stmt = stmt.where(or_(TestCase.name.ilike(like), cast(TestCase.prompt_json, String).ilike(like)))
        agent_clause = agent_scope_clause(TestCase.data_source_ids_json, data_source_id, scope)
        if agent_clause is not None:
            stmt = stmt.where(agent_clause)
        if case_clause is not None:
            stmt = stmt.where(case_clause)
        stmt = stmt.order_by(TestCase.created_at.desc(), TestCase.id)
        if case_filter is None:
            return (await db.scalars(stmt.offset((page - 1) * limit).limit(limit))).all()
        # Whether a case is visible depends on all the agents it targets, which
        # portable SQL can't compare, so choose the page over its scope columns.
        rows = (await db.execute(stmt.with_only_columns(
            TestCase.id, TestCase.data_source_ids_json, maintain_column_froms=True))).all()
        ids = [row.id for row in case_filter(rows)][(page - 1) * limit:page * limit]
        found = {c.id: c for c in await db.scalars(select(TestCase).where(TestCase.id.in_(ids)))} if ids else {}
        return [found[i] for i in ids if i in found]
