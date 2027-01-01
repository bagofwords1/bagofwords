from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from sqlalchemy import and_, or_, func, text, update as sql_update, insert as sql_insert
from sqlalchemy.exc import IntegrityError
from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta
from fastapi import HTTPException

from app.models.instruction_build import InstructionBuild
from app.models.instruction_version import InstructionVersion
from app.models.build_content import BuildContent
from app.models.instruction import Instruction
from app.models.organization import Organization  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (connection, dashboard_layout_version, external_platform, external_user_mapping …)
from app.models.eval import TestRun
from app.core.main_build import main_build_select, resolve_main_build

import logging
from app.ee.audit.service import audit_service
logger = logging.getLogger(__name__)


# A user draft touched more recently than this belongs to a save still running.
USER_DRAFT_IN_USE_SECONDS = 60


class MainBuildChangedError(RuntimeError):
    """The live build moved after a caller prepared a version against it."""


def _generate_build_title(
    source: str,
    added: int = 0,
    modified: int = 0,
    removed: int = 0,
    branch: Optional[str] = None,
) -> str:
    """Generate a human-readable title for the build based on changes."""
    parts = []
    
    if added > 0:
        parts.append(f"Added {added}")
    if modified > 0:
        parts.append(f"Modified {modified}")
    if removed > 0:
        parts.append(f"Removed {removed}")
    
    if parts:
        total = added + modified + removed
        title = ", ".join(parts) + " instruction" + ("s" if total != 1 else "")
    else:
        title = "Empty build"
    
    # Add source context
    if source == 'git' and branch:
        title = f"[{branch}] {title}"
    elif source == 'rollback':
        title = f"Rollback: {title}"
    elif source == 'merge':
        title = f"Merged: {title}"
    
    return title


class BuildService:
    """
    Service for managing InstructionBuild lifecycle.
    Handles creation, draft editing, submission, approval, promotion, diffing, and rollback.
    """
    
    async def create_build(
        self,
        db: AsyncSession,
        org_id: str,
        source: str = 'user',
        user_id: Optional[str] = None,
        job_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        commit_sha: Optional[str] = None,
        branch: Optional[str] = None,
        copy_from_main: bool = True,
    ) -> InstructionBuild:
        """
        Create a new draft build.
        
        Args:
            db: Database session
            org_id: Organization ID
            source: 'user' | 'git' | 'ai'
            user_id: Creator user ID
            job_id: MetadataIndexingJob ID (for git source)
            agent_id: AgentExecution ID (for ai source)
            commit_sha: Git commit SHA (for git source)
            branch: Git branch name (for git source)
            copy_from_main: If True, copy all contents from current main build
        """
        build_number = await self._get_next_build_number(db, org_id)
        
        build = InstructionBuild(
            build_number=build_number,
            status='draft',
            source=source,
            is_main=False,
            organization_id=org_id,
            created_by_user_id=user_id,
            metadata_indexing_job_id=job_id,
            agent_execution_id=agent_id,
            commit_sha=commit_sha,
            branch=branch,
            total_instructions=0,
            added_count=0,
            modified_count=0,
            removed_count=0,
        )
        
        db.add(build)
        # The copy of main is written with the build, in one commit. A draft
        # committed without it could be picked up by another save and promoted,
        # taking every other instruction out of the live set; and a copy that
        # fails must fail the build, for the same reason.
        await db.flush()
        if copy_from_main:
            main_build = await self.get_main_build(db, org_id)
            if main_build:
                build.base_build_id = main_build.id  # base for the merge on promote
                await db.flush()
                copied = await self._copy_build_contents(db, main_build.id, build.id)
                logger.info(f"Copied {copied} instructions from main build to build {build.id}")
        # NB: do NOT db.refresh(build, ['id', 'build_number']) here. `id` is a
        # client-side UUID default and `build_number` is assigned above, so both
        # are already populated after the flush; with expire_on_commit=False the
        # commit doesn't clear them. The refresh was redundant and, when this is
        # called mid-request on a session whose transaction had already been
        # poisoned upstream, it raised "Could not refresh instance" (the 500 seen
        # when publishing a stale build via the auto-merge path).
        await db.commit()
        logger.info(f"Created build {build.id} (#{build.build_number}) for org {org_id}, source={source}")

        return build
    
    async def _copy_build_contents(
        self,
        db: AsyncSession,
        source_build_id: str,
        target_build_id: str,
    ) -> int:
        """
        Copy all BuildContent records from source build to target build.
        Returns the number of records copied.
        """
        # Mark each copied row as carry-over or change (see BuildContent.is_change).
        # Copying from the target's own base — what copy_from_main does — makes
        # every row a carry-over, so the common path needs no extra lookup.
        # Rollback is the other shape: it copies an older build into a base-less
        # build, where every row counts as a change.
        base_id = await self._base_build_id(db, target_build_id)
        copying_base = base_id is not None and str(base_id) == str(source_build_id)

        if base_id is None or copying_base:
            # The two hot shapes, and the only ones where `is_change` is a
            # CONSTANT for every copied row: copy_from_main (all carry-over) and
            # rollback into a base-less build (all changes). Because the flag is
            # constant, the whole snapshot goes in one executemany instead of N
            # ORM objects flushed row by row.
            #
            # Worth being precise about the size of this win: measured on a
            # 1,040-instruction snapshot against a 233k-row table, ORM add() +
            # commit was 0.311s and this path is 0.276s — about 11%. The copy is
            # dominated by SQLite writing the rows and maintaining the indexes,
            # NOT by Python object churn. This is the cheaper, simpler way to
            # write the rows; it is not a fix for the fact that a build snapshots
            # the whole org on every save and delete. That needs drafts to stop
            # carrying full snapshots (see docs/feedback-loops/
            # instruction-write-path-perf-fix.md).
            is_change_value = True if base_id is None else False
            copied_count = await self._copy_contents_bulk(
                db, source_build_id, target_build_id, is_change_value
            )
        else:
            # Mixed shape (copying a build that is neither the target's base nor
            # base-less): `is_change` varies per row, so it still needs the base
            # snapshot and a per-row decision.
            base_versions = await self._base_version_map(db, base_id)
            source_rows = (await db.execute(
                select(BuildContent.instruction_id, BuildContent.instruction_version_id)
                .where(BuildContent.build_id == source_build_id)
            )).all()
            copied_count = 0
            for instruction_id, instruction_version_id in source_rows:
                db.add(BuildContent(
                    build_id=target_build_id,
                    instruction_id=instruction_id,
                    instruction_version_id=instruction_version_id,
                    is_change=(
                        base_versions.get(str(instruction_id))
                        != str(instruction_version_id)
                    ),
                ))
                copied_count += 1

        if copied_count > 0:
            # Update target build's total_instructions count directly via SQL
            await db.execute(
                sql_update(InstructionBuild)
                .where(InstructionBuild.id == target_build_id)
                .values(total_instructions=copied_count)
            )
            await db.commit()

        return copied_count

    async def _copy_contents_bulk(
        self,
        db: AsyncSession,
        source_build_id: str,
        target_build_id: str,
        is_change: bool,
    ) -> int:
        """Copy a snapshot in ONE executemany, with a constant ``is_change``.

        Deliberately Core-level (``insert(BuildContent)`` over dicts) rather than
        ORM ``db.add()`` per row: the ORM path built one Python object and one
        unit-of-work entry per instruction in the organization, which is what
        made every save and delete scale with the size of the workspace.

        Not a raw ``INSERT..SELECT``: ``BuildContent.id`` carries a Python-side
        default (``str(uuid4())``, no server default), so the ids have to be
        generated here. SQLAlchemy still applies the remaining column defaults
        (id, created_at, updated_at) per row on an executemany, so the rows are
        identical to what the ORM path produced -- including ``base_version_id``,
        which is deliberately left NULL: a copied row is not a change, so it has
        no baseline to record (see _stamp_base_version).
        """
        source_rows = (await db.execute(
            select(BuildContent.instruction_id, BuildContent.instruction_version_id)
            .where(BuildContent.build_id == source_build_id)
        )).all()
        if not source_rows:
            return 0

        await db.execute(
            sql_insert(BuildContent),
            [
                {
                    "build_id": target_build_id,
                    "instruction_id": instruction_id,
                    "instruction_version_id": instruction_version_id,
                    "is_change": is_change,
                }
                for instruction_id, instruction_version_id in source_rows
            ],
        )
        return len(source_rows)

    async def _base_build_id(self, db: AsyncSession, build_id: str) -> Optional[str]:
        """The build's base_build_id (what it forked from), or None."""
        base_id = (await db.execute(
            select(InstructionBuild.base_build_id)
            .where(InstructionBuild.id == str(build_id))
        )).scalar()
        return str(base_id) if base_id else None

    async def _base_version_map(self, db: AsyncSession, base_build_id: str) -> dict:
        """{instruction_id: instruction_version_id} snapshot of a base build."""
        rows = (await db.execute(
            select(BuildContent.instruction_id, BuildContent.instruction_version_id)
            .where(BuildContent.build_id == str(base_build_id))
        )).all()
        return {str(iid): str(vid) for iid, vid in rows}

    async def _is_change_against_base(
        self,
        db: AsyncSession,
        build: InstructionBuild,
        instruction_id: str,
        version_id: str,
    ) -> bool:
        """Whether pinning ``instruction_id`` at ``version_id`` in ``build`` is a
        real change relative to the build's base (see BuildContent.is_change).

        One indexed probe on (build_id, instruction_id) — the unique constraint.
        Re-pinning an instruction back to the base's version correctly clears the
        flag, so a revert stops reading as a pending change.
        """
        if not build.base_build_id:
            return True
        base_version_id = (await db.execute(
            select(BuildContent.instruction_version_id).where(
                and_(
                    BuildContent.build_id == str(build.base_build_id),
                    BuildContent.instruction_id == str(instruction_id),
                )
            )
        )).scalar()
        return base_version_id is None or str(base_version_id) != str(version_id)

    async def _current_main_version_id(
        self, db: AsyncSession, instruction_id: str, org_id: str
    ) -> Optional[str]:
        """The version of ``instruction_id`` live on main RIGHT NOW, or None.

        This is the baseline a change staged at this moment is written against:
        every writer (edit_instruction, update_instruction, the harness) derives
        its new text from the live instruction, so the live version is what the
        resulting diff must be measured from. Read from the is_main build rather
        than Instruction.current_version_id, which promote updates via raw SQL
        and can be stale in a cached session (same rule as
        InstructionService._main_text_of).
        """
        return (await db.execute(
            select(BuildContent.instruction_version_id)
            .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
            .where(
                and_(
                    InstructionBuild.is_main == True,  # noqa: E712
                    InstructionBuild.organization_id == str(org_id),
                    InstructionBuild.deleted_at == None,  # noqa: E711
                    BuildContent.instruction_id == str(instruction_id),
                )
            )
            .limit(1)
        )).scalar()

    async def _stamp_base_version(
        self, db: AsyncSession, content: BuildContent, build: InstructionBuild,
        instruction_id: str,
    ) -> None:
        """Record what this build's change to ``instruction_id`` was written
        against — once, on the write that first makes it a change.

        Never overwritten: a second edit in the same build accumulates on top of
        the first (see edit_instruction._load_pending_version), so the baseline
        of the whole pending change is the FIRST edit's starting point. Stamping
        the latest each time would show a reviewer only the most recent tweak
        and silently hide everything staged before it.

        NULL is a valid outcome — an instruction created inside this build has
        no main version to fork from, and '' is the correct base text for it.
        """
        if content.base_version_id is not None:
            return
        content.base_version_id = await self._current_main_version_id(
            db, instruction_id, str(build.organization_id)
        )

    async def get_build(self, db: AsyncSession, build_id: str) -> Optional[InstructionBuild]:
        """Get a build by ID."""
        result = await db.execute(
            select(InstructionBuild)
            .options(selectinload(InstructionBuild.contents))
            .where(
                and_(
                    InstructionBuild.id == build_id,
                    InstructionBuild.deleted_at == None
                )
            )
        )
        return result.scalar_one_or_none()
    
    async def get_main_build(self, db: AsyncSession, org_id: str) -> Optional[InstructionBuild]:
        """Get the main (active/live) build for an organization."""
        return await resolve_main_build(
            db, org_id, options=(selectinload(InstructionBuild.contents),)
        )
    
    async def list_builds(
        self,
        db: AsyncSession,
        org_id: str,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
        created_by_user_id: Optional[str] = None,
        accessible_data_source_ids: Optional[List[str]] = None,
        data_source_id: Optional[str] = None,
        folder_branch=None,
        folder_read_filter=None,
    ) -> Dict[str, Any]:
        """List builds for an organization with optional status filter.

        If ``accessible_data_source_ids`` is provided (i.e. the caller is not
        an org-level admin), exclude any build that contains an instruction
        scoped to a data source the user cannot access. Builds whose
        instructions are all global (no DS) or whose touched DSs are a subset
        of ``accessible_data_source_ids`` are included.
        """
        # Base conditions
        conditions = [
            InstructionBuild.organization_id == org_id,
            InstructionBuild.deleted_at == None
        ]

        if status:
            conditions.append(InstructionBuild.status == status)

        if created_by_user_id:
            conditions.append(InstructionBuild.created_by_user_id == created_by_user_id)

        if accessible_data_source_ids is not None:
            from app.models.instruction import instruction_data_source_association as idsa
            allowed = list(accessible_data_source_ids)
            # Exclude builds containing any instruction scoped to a DS not in `allowed`.
            forbidden_subq = (
                select(BuildContent.build_id)
                .join(idsa, idsa.c.instruction_id == BuildContent.instruction_id)
                .where(idsa.c.data_source_id.notin_(allowed) if allowed else True)
            )
            conditions.append(InstructionBuild.id.notin_(forbidden_subq))

        if folder_read_filter is not None:
            hidden_changes = select(BuildContent.build_id).join(Instruction).where(
                BuildContent.is_change.is_(True), Instruction.scope_mode == "targeted",
                ~folder_read_filter,
            )
            conditions.append(InstructionBuild.id.notin_(hidden_changes))

        if folder_branch is not None:
            from app.models.folder import folder_instructions
            from app.models.data_source import DataSource
            from app.models.instruction import instruction_data_source_association as idsa
            direct = select(folder_instructions.c.instruction_id).where(folder_instructions.c.folder_id.in_(folder_branch))
            agents = select(idsa.c.instruction_id).join(DataSource, DataSource.id == idsa.c.data_source_id).where(
                DataSource.folder_id.in_(folder_branch), DataSource.organization_id == org_id)
            conditions.append(InstructionBuild.id.in_(select(BuildContent.build_id).where(
                BuildContent.instruction_id.in_(direct.union(agents)))))
        if data_source_id:
            from app.models.instruction import instruction_data_source_association as idsa
            # Restrict to builds that contain at least one instruction scoped to this DS.
            included_subq = (
                select(BuildContent.build_id)
                .join(idsa, idsa.c.instruction_id == BuildContent.instruction_id)
                .where(idsa.c.data_source_id == data_source_id)
            )
            conditions.append(InstructionBuild.id.in_(included_subq))
        
        # Count total
        count_query = select(func.count()).select_from(
            select(InstructionBuild).where(and_(*conditions)).subquery()
        )
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0
        
        # Fetch builds with user relationships
        query = (
            select(InstructionBuild)
            .options(
                selectinload(InstructionBuild.created_by_user),
                selectinload(InstructionBuild.approved_by_user),
            )
            .where(and_(*conditions))
            .order_by(InstructionBuild.build_number.desc())
            .offset(skip)
            .limit(limit)
        )
        
        result = await db.execute(query)
        builds = list(result.scalars().all())
        
        # Fetch latest test run per build
        build_ids = [str(b.id) for b in builds]
        test_runs_by_build = {}
        
        if build_ids:
            # Subquery to get max started_at per build_id
            latest_run_subq = (
                select(
                    TestRun.build_id,
                    func.max(TestRun.started_at).label('max_started')
                )
                .where(TestRun.build_id.in_(build_ids))
                .group_by(TestRun.build_id)
                .subquery()
            )
            
            # Query to get the actual test runs
            runs_query = (
                select(TestRun)
                .join(
                    latest_run_subq,
                    and_(
                        TestRun.build_id == latest_run_subq.c.build_id,
                        TestRun.started_at == latest_run_subq.c.max_started
                    )
                )
            )
            runs_result = await db.execute(runs_query)
            runs = runs_result.scalars().all()
            
            for run in runs:
                test_runs_by_build[run.build_id] = run

        # Batch-resolve trace coordinates (report_id, completion_id) for any
        # builds that were created by an agent execution, so the UI can wire
        # a "View trace" button without an extra round-trip per row.
        trace_by_exec_id: Dict[str, Dict[str, Optional[str]]] = {}
        exec_ids = [str(b.agent_execution_id) for b in builds if getattr(b, 'agent_execution_id', None)]
        if exec_ids:
            from app.models.agent_execution import AgentExecution
            exec_stmt = (
                select(
                    AgentExecution.id,
                    AgentExecution.report_id,
                    AgentExecution.completion_id,
                )
                .where(AgentExecution.id.in_(exec_ids))
            )
            exec_result = await db.execute(exec_stmt)
            for row in exec_result.all():
                trace_by_exec_id[str(row[0])] = {
                    "report_id": str(row[1]) if row[1] else None,
                    "completion_id": str(row[2]) if row[2] else None,
                }

        # Enrich builds with test run data and user info
        enriched_items = []
        for build in builds:
            # Get user names from relationships
            created_by_name = None
            if build.created_by_user:
                created_by_name = getattr(build.created_by_user, 'full_name', None) or getattr(build.created_by_user, 'name', None)
            
            approved_by_name = None
            if build.approved_by_user:
                approved_by_name = getattr(build.approved_by_user, 'full_name', None) or getattr(build.approved_by_user, 'name', None)
            
            exec_id = str(build.agent_execution_id) if getattr(build, 'agent_execution_id', None) else None
            trace_coords = trace_by_exec_id.get(exec_id) if exec_id else None

            build_dict = {
                "id": str(build.id),
                "build_number": build.build_number,
                "title": build.title,
                "description": build.description,
                "agent_execution_id": exec_id,
                "report_id": trace_coords.get("report_id") if trace_coords else None,
                "completion_id": trace_coords.get("completion_id") if trace_coords else None,
                "status": build.status,
                "source": build.source,
                "is_main": build.is_main,
                "base_build_id": build.base_build_id,
                "commit_sha": build.commit_sha,
                "branch": build.branch,
                "total_instructions": build.total_instructions,
                "added_count": build.added_count,
                "modified_count": build.modified_count,
                "removed_count": build.removed_count,
                "created_at": build.created_at,
                "approved_at": build.approved_at,
                "git_branch_name": build.git_branch_name,
                "git_pr_url": build.git_pr_url,
                "git_pushed_at": build.git_pushed_at,
                "created_by_user_id": build.created_by_user_id,
                "created_by_user_name": created_by_name,
                "approved_by_user_id": build.approved_by_user_id,
                "approved_by_user_name": approved_by_name,
                "test_run_id": None,
                "test_status": None,
                "test_passed": None,
                "test_failed": None,
                "test_errors": None,
            }
            
            # Add test run data if exists
            run = test_runs_by_build.get(str(build.id))
            if run:
                build_dict["test_run_id"] = str(run.id)
                summary = run.summary_json or {}
                passed = summary.get('passed', 0)
                failed = summary.get('failed', 0)
                build_dict["test_passed"] = passed
                build_dict["test_failed"] = failed
                errors = summary.get('errors', 0)
                build_dict["test_errors"] = errors
                if run.status in ('success', 'error', 'stopped'):
                    build_dict["test_status"] = 'failed' if failed + errors > 0 else ('passed' if passed > 0 else None)
                elif run.status == 'in_progress':
                    build_dict["test_status"] = 'pending'
            
            enriched_items.append(build_dict)
        
        return {
            "items": enriched_items,
            "total": total,
            "page": (skip // limit) + 1 if limit > 0 else 1,
            "per_page": limit,
            "pages": (total + limit - 1) // limit if limit > 0 else 1
        }
    
    async def get_or_create_draft_build(
        self,
        db: AsyncSession,
        org_id: str,
        source: str = 'user',
        user_id: Optional[str] = None,
        metadata_indexing_job_id: Optional[str] = None,
        agent_execution_id: Optional[str] = None,
        commit_sha: Optional[str] = None,
        branch: Optional[str] = None,
    ) -> InstructionBuild:
        """
        Get an existing draft build or create a new one.
        Used for accumulating user changes before submission.

        For git syncs, creates a new build per job (no reuse).
        For ai source, creates a new build per agent execution (training session).
        For user changes, reuses existing draft build if available.
        """
        # For git source with a job ID, always create a new build (one per sync job)
        # Git syncs copy from main to preserve user-created instructions
        if source == 'git' and metadata_indexing_job_id:
            return await self.create_build(
                db, org_id,
                source=source,
                user_id=user_id,
                job_id=metadata_indexing_job_id,
                commit_sha=commit_sha,
                branch=branch,
                copy_from_main=True  # Preserve user-created instructions
            )

        # For ai source with agent_execution_id, scope to specific training session
        if source == 'ai' and agent_execution_id:
            result = await db.execute(
                select(InstructionBuild)
                .where(
                    and_(
                        InstructionBuild.organization_id == org_id,
                        InstructionBuild.status == 'draft',
                        InstructionBuild.source == source,
                        InstructionBuild.agent_execution_id == agent_execution_id,
                        InstructionBuild.deleted_at == None
                    )
                )
                .limit(1)
            )
            existing = result.scalar_one_or_none()

            if existing:
                return existing

            return await self.create_build(
                db, org_id, source=source, user_id=user_id, agent_id=agent_execution_id
            )

        # For user sources (or ai without execution id), check for existing draft build
        result = await db.execute(
            select(InstructionBuild)
            .where(
                and_(
                    InstructionBuild.organization_id == org_id,
                    InstructionBuild.status == 'draft',
                    InstructionBuild.source == source,
                    InstructionBuild.deleted_at == None
                )
            )
            .order_by(InstructionBuild.created_at.desc())
            .limit(1)
        )
        existing = result.scalar_one_or_none()

        if existing and (source != 'user' or await self._take_over_draft(db, existing)):
            return existing

        return await self.create_build(db, org_id, source=source, user_id=user_id)

    async def _take_over_draft(self, db: AsyncSession, build: InstructionBuild) -> bool:
        """Whether this save may continue a user draft it found.

        A save creates, fills and promotes its draft within one request, so a
        draft touched moments ago belongs to another save that is still running:
        adding to it would race with its promotion. Only a draft left behind is
        taken over, and by one save: the update below matches for one of them.
        """
        seen = build.updated_at
        now = datetime.utcnow()
        if seen is not None and now - seen < timedelta(seconds=USER_DRAFT_IN_USE_SECONDS):
            return False
        taken = await db.execute(
            sql_update(InstructionBuild)
            .where(InstructionBuild.id == build.id, InstructionBuild.status == 'draft',
                   InstructionBuild.updated_at == seen)
            .values(updated_at=now).execution_options(synchronize_session=False)
        )
        await db.commit()
        return taken.rowcount == 1
    
    async def update_build_description(
        self,
        db: AsyncSession,
        build_id: str,
        description: Optional[str],
    ) -> Optional[InstructionBuild]:
        """Set a build's free-text description. Used by the knowledge harness
        to attach a commit-message style rationale derived from tool-call
        evidence. Safe to call on any build status — the description field is
        metadata, not part of the instruction snapshot."""
        build = await self.get_build(db, build_id)
        if not build:
            return None
        build.description = description
        await db.commit()
        await db.refresh(build)
        return build

    # ==================== Draft Editing ====================

    async def add_to_build(
        self,
        db: AsyncSession,
        build_id: str,
        instruction_id: str,
        version_id: str,
    ) -> BuildContent:
        """
        Add or update an instruction version in a draft build.
        Raises error if build is not in draft status.
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")
        
        if not build.can_be_edited:
            raise HTTPException(status_code=400, detail="Build is not editable (must be draft or pending_approval)")

        # The pinned version must be one of THIS instruction's versions, in the
        # build's own org. Otherwise a caller could pin another instruction's
        # version (say, one on an agent they can't see), read its text back
        # from the build's contents, or promote it as their own.
        owner = (await db.execute(
            select(InstructionVersion.instruction_id, Instruction.organization_id)
            .join(Instruction, Instruction.id == InstructionVersion.instruction_id)
            .where(InstructionVersion.id == str(version_id))
        )).first()
        if (
            owner is None
            or str(owner[0]) != str(instruction_id)
            or str(owner[1]) != str(build.organization_id)
        ):
            raise HTTPException(status_code=404, detail="Version not found for this instruction")

        # Check if instruction already exists in build
        existing = await db.execute(
            select(BuildContent).where(
                and_(
                    BuildContent.build_id == build_id,
                    BuildContent.instruction_id == instruction_id
                )
            )
        )
        existing_content = existing.scalar_one_or_none()
        
        if existing_content:
            # Update to new version (only if version actually changed)
            if existing_content.instruction_version_id != version_id:
                # Stamp BEFORE repointing: the baseline is what was live when
                # this build first touched the instruction, and _stamp_base_version
                # is a no-op once set, so repeated edits keep the first baseline.
                await self._stamp_base_version(
                    db, existing_content, build, instruction_id
                )
                existing_content.instruction_version_id = version_id
                existing_content.is_change = await self._is_change_against_base(
                    db, build, instruction_id, version_id
                )
                build.modified_count += 1
                # Auto-generate title based on updated stats
                build.title = _generate_build_title(
                    source=build.source,
                    added=build.added_count,
                    modified=build.modified_count,
                    removed=build.removed_count,
                    branch=build.branch,
                )
            await db.commit()
            return existing_content
        else:
            # Add new content
            content = BuildContent(
                build_id=build_id,
                instruction_id=instruction_id,
                instruction_version_id=version_id,
                is_change=await self._is_change_against_base(
                    db, build, instruction_id, version_id
                ),
                base_version_id=await self._current_main_version_id(
                    db, instruction_id, str(build.organization_id)
                ),
            )
            db.add(content)
            build.total_instructions += 1
            build.added_count += 1
            # Auto-generate title based on updated stats
            build.title = _generate_build_title(
                source=build.source,
                added=build.added_count,
                modified=build.modified_count,
                removed=build.removed_count,
                branch=build.branch,
            )
            try:
                await db.commit()
                return content
            except IntegrityError:
                # A concurrent add_to_build for the same (build, instruction)
                # won the race to `uq_build_content_build_instruction`. Before
                # this guard that surfaced as a 500 and poisoned the session,
                # which is the `edit_instruction`-under-load failure. Recover by
                # re-reading the winner's row and updating it to our version.
                await db.rollback()
                existing = await db.execute(
                    select(BuildContent).where(
                        and_(
                            BuildContent.build_id == build_id,
                            BuildContent.instruction_id == instruction_id,
                        )
                    )
                )
                existing_content = existing.scalar_one_or_none()
                if existing_content is None:
                    # Not the conflict we assumed — surface it.
                    raise
                if existing_content.instruction_version_id != version_id:
                    build = await self.get_build(db, build_id)
                    if build is not None:
                        await self._stamp_base_version(
                            db, existing_content, build, instruction_id
                        )
                    existing_content.instruction_version_id = version_id
                    existing_content.is_change = await self._is_change_against_base(
                        db, build, instruction_id, version_id
                    )
                    if build is not None:
                        build.modified_count += 1
                    await db.commit()
                return existing_content

    async def remove_from_build(
        self,
        db: AsyncSession,
        build_id: str,
        instruction_id: str,
    ) -> bool:
        """
        Remove an instruction from a draft build.
        Raises error if build is not in draft status.
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")
        
        if not build.can_be_edited:
            raise HTTPException(status_code=400, detail="Build is not editable (must be draft or pending_approval)")
        
        result = await db.execute(
            select(BuildContent).where(
                and_(
                    BuildContent.build_id == build_id,
                    BuildContent.instruction_id == instruction_id
                )
            )
        )
        content = result.scalar_one_or_none()
        
        if not content:
            return False
        
        await db.delete(content)
        build.total_instructions = max(0, build.total_instructions - 1)
        build.removed_count += 1
        # Auto-generate title based on updated stats
        build.title = _generate_build_title(
            source=build.source,
            added=build.added_count,
            modified=build.modified_count,
            removed=build.removed_count,
            branch=build.branch,
        )
        await db.commit()
        return True
    
    async def get_build_contents(
        self,
        db: AsyncSession,
        build_id: str,
    ) -> List[BuildContent]:
        """Get all contents of a build with instruction and version details."""
        result = await db.execute(
            select(BuildContent)
            .options(
                selectinload(BuildContent.instruction),
                selectinload(BuildContent.instruction_version),
            )
            .where(BuildContent.build_id == build_id)
        )
        return list(result.scalars().all())

    async def get_build_data_source_ids(
        self,
        db: AsyncSession,
        build_id: str,
    ) -> list[str]:
        """Return distinct data_source_ids touched by all instructions in a build.

        Used for strict per-DS permission enforcement on build publish/submit/rollback:
        the acting user must hold `manage_instructions` on every returned DS (admin
        bypass via `manage_instructions` is handled in the resolver).
        """
        result = await db.execute(
            select(BuildContent)
            .options(selectinload(BuildContent.instruction).selectinload(Instruction.data_sources))
            .where(BuildContent.build_id == build_id)
        )
        ds_ids: set[str] = set()
        for content in result.scalars().all():
            inst = content.instruction
            if inst and inst.data_sources:
                for ds in inst.data_sources:
                    ds_ids.add(str(ds.id))
        return list(ds_ids)

    async def get_build_instruction_ids(self, db: AsyncSession, build_id: str) -> set[str]:
        """Every instruction pinned in ``build_id`` (the whole snapshot)."""
        rows = (await db.execute(
            select(BuildContent.instruction_id).where(BuildContent.build_id == str(build_id))
        )).scalars().all()
        return {str(r) for r in rows}

    async def get_build_changed_instruction_ids(self, db: AsyncSession, build_id: str) -> set[str]:
        """Instructions whose live state changes if ``build_id`` goes live.

        A build is a whole-org snapshot, so most rows are carry-overs from its
        base. The real change set is the rows flagged ``is_change`` plus the
        instructions the base had and this build dropped. A build with no base
        replaces everything, so every row counts.
        """
        base_id = await self._base_build_id(db, build_id)
        if base_id is None:
            return await self.get_build_instruction_ids(db, build_id)
        rows = (await db.execute(
            select(BuildContent.instruction_id, BuildContent.is_change)
            .where(BuildContent.build_id == str(build_id))
        )).all()
        in_build = {str(iid) for iid, _ in rows}
        changed = {str(iid) for iid, is_change in rows if is_change}
        removed = await self.get_build_instruction_ids(db, base_id) - in_build
        return changed | removed

    async def get_instruction_scopes(
        self, db: AsyncSession, instruction_ids,
    ) -> dict[str, set[str]]:
        """{instruction_id: data_source_ids}. An empty set means a global instruction."""
        from app.models.instruction import instruction_data_source_association as idsa
        ids = [str(i) for i in instruction_ids]
        scopes: dict[str, set[str]] = {i: set() for i in ids}
        if not ids:
            return scopes
        rows = (await db.execute(
            select(idsa.c.instruction_id, idsa.c.data_source_id)
            .where(idsa.c.instruction_id.in_(ids))
        )).all()
        for iid, ds_id in rows:
            scopes[str(iid)].add(str(ds_id))
        return scopes

    async def visible_instruction_ids(
        self,
        db: AsyncSession,
        org_id: str,
        user_id: str,
        instruction_ids,
        accessible_data_source_ids,
    ) -> set[str]:
        """The subset of ``instruction_ids`` the user may read.

        Same rule as ``InstructionService.user_can_view_instruction``: global
        instructions are visible to everyone. A scoped one is visible when the
        user can access one of its agents (explicit access or a public agent),
        or when they wrote it.
        """
        from app.models.data_source import DataSource
        scopes = await self.get_instruction_scopes(db, instruction_ids)
        public_ids = {
            str(r) for r in (await db.execute(
                select(DataSource.id).where(
                    DataSource.organization_id == str(org_id),
                    DataSource.is_public == True,  # noqa: E712
                )
            )).scalars().all()
        }
        allowed = {str(d) for d in accessible_data_source_ids} | public_ids
        from app.services.folder_knowledge import instruction_scope
        from app.models.folder import folder_instructions
        from app.core.permission_resolver import resolve_permissions
        rights = await resolve_permissions(db, user_id, org_id)
        folders = [fid for (kind, fid), perms in rights.resource_permissions.items()
                   if kind == "folder" and perms & {"view", "manage_instructions"}]
        visible = set(await db.scalars(select(Instruction.id).where(
            Instruction.id.in_(scopes), Instruction.organization_id == org_id,
            or_(instruction_scope(allowed), Instruction.id.in_(select(folder_instructions.c.instruction_id)
                .where(folder_instructions.c.folder_id.in_(folders)))))))
        hidden = set(scopes) - visible
        if hidden:
            authored = (await db.execute(
                select(Instruction.id).where(
                    Instruction.id.in_(list(hidden)),
                    Instruction.user_id == str(user_id),
                    Instruction.data_sources.any(),
                )
            )).scalars().all()
            visible |= {str(i) for i in authored}
        return visible

    async def _filter_build_contents(
        self,
        db: AsyncSession,
        build_id: str,
        instruction_ids: List[str],
    ) -> int:
        """
        Filter build contents to only include specified instructions from the NEW additions.
        Only removes instructions that were added in this build and are NOT in the provided list.
        Instructions inherited from the base build are preserved.

        Args:
            build_id: The build to filter
            instruction_ids: List of instruction IDs to keep (from the new additions)

        Returns:
            Number of instructions removed
        """
        build = await self.get_build(db, build_id)
        if not build:
            return 0

        # Get the set of instruction IDs that were inherited from the base build
        inherited_instruction_ids: set = set()
        if build.base_build_id:
            base_contents_result = await db.execute(
                select(BuildContent.instruction_id).where(BuildContent.build_id == build.base_build_id)
            )
            inherited_instruction_ids = set(row[0] for row in base_contents_result.fetchall())

        # Get all current contents
        result = await db.execute(
            select(BuildContent).where(BuildContent.build_id == build_id)
        )
        all_contents = list(result.scalars().all())

        # Find contents to remove:
        # - Only remove instructions that are NOT in the inherited set (i.e., newly added)
        # - AND are NOT in the allowed instruction_ids list
        instruction_ids_set = set(instruction_ids)
        to_remove = [
            c for c in all_contents
            if c.instruction_id not in inherited_instruction_ids  # Was added in this build
            and c.instruction_id not in instruction_ids_set       # And not selected by user
        ]

        # Remove them
        for content in to_remove:
            await db.delete(content)

        # Update build stats if any were removed
        if to_remove:
            build.total_instructions = max(0, build.total_instructions - len(to_remove))
            build.added_count = max(0, build.added_count - len(to_remove))
            build.title = _generate_build_title(
                source=build.source,
                added=build.added_count,
                modified=build.modified_count,
                removed=build.removed_count,
                branch=build.branch,
            )

            await db.commit()
            logger.info(f"Filtered build {build_id}: removed {len(to_remove)} unselected new instructions (preserved {len(inherited_instruction_ids)} inherited)")

        return len(to_remove)
    
    # ==================== Lifecycle ====================
    
    async def submit_build(
        self,
        db: AsyncSession,
        build_id: str,
        user_id: Optional[str] = None,
    ) -> InstructionBuild:
        """
        Submit a draft build for approval.
        Transitions: draft -> pending_approval
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")

        if not build.can_be_submitted:
            raise HTTPException(
                status_code=400,
                detail=f"Build cannot be submitted (current status: {build.status})"
            )

        build.status = 'pending_approval'
        await db.commit()

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(build.organization_id),
                action="build.submitted",
                user_id=user_id,
                resource_type="instruction_build",
                resource_id=str(build.id),
                details={"build_number": build.build_number, "title": build.title},
                commit=False,
            )
        except Exception:
            pass

        return build
    
    async def approve_build(
        self,
        db: AsyncSession,
        build_id: str,
        approved_by_user_id: Optional[str] = None,
    ) -> InstructionBuild:
        """
        Approve a pending build.
        Transitions: pending_approval -> approved
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")

        if not build.can_be_approved:
            raise HTTPException(
                status_code=400,
                detail=f"Build cannot be approved (current status: {build.status})"
            )

        build.status = 'approved'
        build.approved_by_user_id = approved_by_user_id
        build.approved_at = datetime.utcnow()
        await db.commit()

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(build.organization_id),
                action="build.approved",
                user_id=approved_by_user_id,
                resource_type="instruction_build",
                resource_id=str(build.id),
                details={"build_number": build.build_number, "title": build.title},
                commit=False,
            )
        except Exception:
            pass

        return build

    async def reject_build(
        self,
        db: AsyncSession,
        build_id: str,
        user_id: str,
        reason: Optional[str] = None,
    ) -> InstructionBuild:
        """
        Reject a pending build.
        Transitions: pending_approval -> rejected
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")

        if not build.can_be_approved:  # Same check - can only reject pending builds
            raise HTTPException(
                status_code=400,
                detail=f"Build cannot be rejected (current status: {build.status})"
            )

        build.status = 'rejected'
        build.approved_by_user_id = user_id  # Reviewer
        build.approved_at = datetime.utcnow()
        build.rejection_reason = reason
        await db.commit()
        await db.refresh(build)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(build.organization_id),
                action="build.rejected",
                user_id=user_id,
                resource_type="instruction_build",
                resource_id=str(build.id),
                details={"build_number": build.build_number, "title": build.title, "reason": reason},
            )
        except Exception:
            pass

        return build
    
    async def _lock_main(self, db: AsyncSession, org_id: str, build_id: str) -> Optional[str]:
        """Lock the org's current main build, so promotions queue up behind each
        other, and return its id (None: the org has no main yet)."""
        # SQLite ignores FOR UPDATE. A write first takes its single-writer lock,
        # so the main read next is still the main when this promotion commits.
        await db.execute(
            sql_update(InstructionBuild).where(InstructionBuild.id == build_id)
            .values(updated_at=InstructionBuild.updated_at).execution_options(synchronize_session=False)
        )
        return await self.lock_main(db, org_id)

    @staticmethod
    async def lock_main(db: AsyncSession, org_id: str) -> Optional[str]:
        """Hold the org's main build until the transaction ends; its id."""
        while True:
            # key_share: a build that names this main as its base, in a
            # transaction still open, is not in the way (two saves that each
            # forked from it would otherwise wait for each other).
            main_id = (await db.execute(main_build_select(org_id).with_for_update(key_share=True).limit(1))).scalar_one_or_none()
            # PostgreSQL returns no row when the one it waited for stopped being
            # main meanwhile. Look again: there is a new one.
            if main_id or not (await db.execute(main_build_select(org_id).limit(1))).scalar_one_or_none():
                return str(main_id) if main_id else None

    async def _catch_up_with_main(self, db: AsyncSession, build_id: str, main_id: Optional[str]) -> None:
        """Bring a build up to date with a main that moved on since it was forked.

        A build is a full snapshot. Two saves at the same moment fork from the
        same main, and promoting the second one as it is would undo the first.
        Everything this build did not touch is taken from the current main; what
        it changed, added or removed stays. A build forked from the current main
        (the usual case) is left alone, and so is a rollback or a git branch,
        which replaces main on purpose. Any other build without a base was made
        before the organization had a main build: all of it is its own change.
        """
        base_id, source = (await db.execute(select(InstructionBuild.base_build_id, InstructionBuild.source)
                                            .where(InstructionBuild.id == str(build_id)))).one()
        if not main_id or base_id == main_id or str(build_id) == main_id:
            return
        if not base_id and source in ('rollback', 'git'):
            return
        base, live = await self._base_version_map(db, base_id) if base_id else {}, await self._base_version_map(db, main_id)
        mine = {str(c.instruction_id): c for c in (await db.execute(
            select(BuildContent).where(BuildContent.build_id == str(build_id))
        )).scalars().all()}
        added = []
        for instruction_id, version_id in live.items():
            content = mine.get(instruction_id)
            if content is None:
                if instruction_id not in base:  # new since; one that base had was removed by this build
                    added.append({"build_id": str(build_id), "instruction_id": instruction_id,
                                  "instruction_version_id": version_id, "is_change": False})
            elif str(content.instruction_version_id) == base.get(instruction_id):
                content.instruction_version_id = version_id
        for instruction_id, content in mine.items():
            if instruction_id not in live and str(content.instruction_version_id) == base.get(instruction_id):
                await db.delete(content)  # removed from main since
        await db.flush()
        if added:
            await db.execute(sql_insert(BuildContent), added)
        await db.execute(
            sql_update(InstructionBuild).where(InstructionBuild.id == str(build_id))
            .values(base_build_id=main_id, total_instructions=select(func.count()).select_from(BuildContent)
                    .where(BuildContent.build_id == str(build_id)).scalar_subquery())
            .execution_options(synchronize_session=False)
        )
        logger.info("Build %s: caught up with main %s (forked from %s)", build_id, main_id, base_id)

    async def _claim_main(
        self,
        db: AsyncSession,
        org_id: str,
        build_id: str,
        *,
        expected_main_build_id: Optional[str] = None,
        enforce_expected_main: bool = False,
    ) -> None:
        """Make ``build_id`` the org's one and only main build.

        Exactly one build per org may carry is_main — every instruction read
        resolves against it, and a second one used to hard-break the whole
        instruction surface (list, counts and the agent's own context all raised
        MultipleResultsFound). Two promotions racing inside one org could
        produce that: each cleared the mains it could see, then set its own,
        and neither saw the other's not-yet-committed claim.

        Two things stop that here. `_lock_main` serializes promotions
        behind the current main row, so the second promotion only proceeds once
        the first has committed and can therefore see (and clear) it. And when
        there is no current main to lock — a first promotion, or two builds
        arriving in the same instant — the partial unique index added in
        migration `mainbuild01` turns the losing claim into an IntegrityError
        rather than a silently corrupt org, which the retry below resolves by
        re-reading the now-visible main and clearing it.
        """
        from sqlalchemy.exc import IntegrityError

        attempts = 3
        for attempt in range(attempts):
            try:
                # A SAVEPOINT, not the outer transaction: a losing claim must be
                # undoable without discarding the caller's work or expiring the
                # ORM objects promote_build still reads afterwards.
                async with db.begin_nested():
                    current_main_id = await self._lock_main(db, org_id, build_id)
                    if enforce_expected_main and (
                        (str(current_main_id) if current_main_id else None)
                        != (str(expected_main_build_id) if expected_main_build_id else None)
                    ):
                        raise MainBuildChangedError(
                            "Main build changed while the review action was being applied"
                        )
                    await self._catch_up_with_main(db, build_id, current_main_id)

                    await db.execute(
                        sql_update(InstructionBuild)
                        .where(
                            and_(
                                InstructionBuild.organization_id == org_id,
                                InstructionBuild.is_main == True,  # noqa: E712
                                InstructionBuild.id != build_id,
                            )
                        )
                        .values(is_main=False)
                    )
                    # Set this build as main. Use a raw SQL update (instead of
                    # mutating the ORM attribute) so the change is guaranteed to
                    # be persisted in the same transaction as the raw update
                    # above — relying on ORM dirty-tracking next to a raw UPDATE
                    # on the same table is fragile.
                    await db.execute(
                        sql_update(InstructionBuild)
                        .where(InstructionBuild.id == build_id)
                        .values(is_main=True)
                    )
                return
            except IntegrityError:
                # Another promotion committed its claim between our clear and
                # our set. The savepoint is rolled back; retry, since the winner
                # is now visible and the next pass will clear it first.
                if attempt == attempts - 1:
                    raise
                logger.warning(
                    "Concurrent main-build promotion for org %s; retrying claim "
                    "for build %s (attempt %d/%d)",
                    org_id, build_id, attempt + 2, attempts,
                )

    async def promote_build(
        self,
        db: AsyncSession,
        build_id: str,
        user_id: Optional[str] = None,
        trigger_reliability: bool = True,
        *,
        expected_main_build_id: Optional[str] = None,
        enforce_expected_main: bool = False,
        apply_staged_deactivation: Optional[bool] = None,
    ) -> InstructionBuild:
        """
        Promote an approved build to main.
        Sets is_main=True on this build and is_main=False on the previous main build.
        Also updates Instruction.current_version_id for all instructions in the build.

        ``apply_staged_deactivation`` (default: the build is an AI suggestion)
        lets a staged ``status='draft'`` version switch its live row off — see
        the status note below. Auto-merge passes the ORIGINATING build's answer,
        since the merged build it promotes is its own source ('merge').
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")

        if not build.can_be_promoted:
            raise HTTPException(
                status_code=400,
                detail=f"Build cannot be promoted (status: {build.status}, is_main: {build.is_main})"
            )

        await self._claim_main(
            db,
            str(build.organization_id),
            build_id,
            expected_main_build_id=expected_main_build_id,
            enforce_expected_main=enforce_expected_main,
        )
        # Keep the in-memory object consistent for any caller that reads it.
        build.is_main = True
        if apply_staged_deactivation is None:
            apply_staged_deactivation = build.source == "ai"

        # Update Instruction.current_version_id AND sync the versioned fields
        # onto the live row. Training/knowledge tools stage edits as versions
        # without mutating the row, so the row's text/title/category stay on
        # the previous version until promotion. Loaders that read inst.text
        # directly (legacy fallback, ReportAgentPanel fetch) require this sync.
        from app.models.instruction_version import InstructionVersion
        # Only sync instructions this promote actually changes. A user draft is
        # a copy of main (`copy_from_main`), so most of its rows carry versions
        # that are already live — re-writing them is a redundant UPDATE that
        # (a) runs under the org-wide promote lock, extending its hold time and
        # serializing every other write in the org, and (b) bumps `updated_at`
        # on instructions the user never touched. Filtering to rows whose live
        # `current_version_id` differs shrinks the loop from O(instructions in
        # the org) to the handful genuinely promoted in this build.
        #
        # The version pointer alone is not a sufficient test, though: a brand-new
        # AI-suggested instruction is created with `current_version_id` already
        # pointing at the staged version (see instruction_service.create_instruction),
        # while the live row stays `draft` until promotion flips it. Matching on
        # the pointer only would skip exactly those rows, leaving accepted
        # knowledge-harness suggestions stuck at `draft` — invisible to every
        # context loader (they filter `status == "published"`) and labelled
        # "Inactive" in the UI. So also take rows whose staged version is
        # `published` while the live row is not: precisely the set the status
        # flip below acts on.
        rows = await db.execute(
            select(
                BuildContent.instruction_id,
                BuildContent.instruction_version_id,
                InstructionVersion.text,
                InstructionVersion.title,
                InstructionVersion.description,
                InstructionVersion.kind,
                InstructionVersion.load_mode,
                InstructionVersion.applicable_modes,
                InstructionVersion.applicable_channels,
                InstructionVersion.category_ids,
                InstructionVersion.status,
                InstructionVersion.folder_ids, InstructionVersion.scope_mode, InstructionVersion.data_source_ids, Instruction.owner_folder_id,
                BuildContent.is_change,
            )
            .join(
                InstructionVersion,
                InstructionVersion.id == BuildContent.instruction_version_id,
            )
            .join(
                Instruction,
                Instruction.id == BuildContent.instruction_id,
            )
            .where(BuildContent.build_id == build_id)
            .where(
                or_(
                    BuildContent.instruction_version_id.is_distinct_from(
                        Instruction.current_version_id
                    ),
                    and_(
                        InstructionVersion.status == "published",
                        Instruction.status.is_distinct_from("published"),
                    ),
                )
            )
        )
        for instruction_id, version_id, v_text, v_title, v_description, v_kind, v_load_mode, v_applicable_modes, v_applicable_channels, v_category_ids, v_status, v_folders, v_scope, v_agents, owner_folder, is_change in rows.all():
            category = None
            if v_category_ids:
                category = v_category_ids[0] if isinstance(v_category_ids, list) else v_category_ids
            values = {"current_version_id": version_id}
            if v_folders is not None and v_scope:
                from app.models.folder import folder_instructions, Folder
                from app.services.folder_knowledge import instruction_folder_ids
                from app.core.permission_resolver import resolve_permissions
                from sqlalchemy import delete
                existing = set(await instruction_folder_ids(db, instruction_id))
                target = set(v_folders)
                if existing or target or owner_folder:
                    from app.models.instruction import instruction_data_source_association as agent_links
                    from app.models.data_source import DataSource

                    live_agents = set(await db.scalars(select(agent_links.c.data_source_id).where(
                        agent_links.c.instruction_id == instruction_id)))
                    target_agents = set(v_agents or [])
                    # Authority is needed over rules this build changes or moves.
                    # A build also re-syncs rules it leaves untouched (e.g. one
                    # whose live row carries someone else's pending edit);
                    # demanding folder rights over those made one curator's open
                    # suggestion block every author whose rights don't cover it.
                    if is_change or existing != target or live_agents != target_agents:
                        rights = await resolve_permissions(db, user_id, build.organization_id) if user_id else None
                        folder_targets = existing | target | ({owner_folder} if owner_folder else set())
                        if not rights or any(not rights.has_resource_permission("folder", fid, "manage_instructions")
                                             for fid in folder_targets):
                            raise HTTPException(403, "Folder scope unavailable")
                        if any(not rights.has_resource_permission("data_source", aid, "manage_instructions")
                               for aid in live_agents | target_agents):
                            raise HTTPException(403, "Agent scope unavailable")
                    if live_agents != target_agents:
                        valid_agents = set(await db.scalars(select(DataSource.id).where(
                            DataSource.organization_id == build.organization_id, DataSource.deleted_at.is_(None),
                            DataSource.id.in_(target_agents))))
                        if valid_agents != target_agents:
                            raise HTTPException(403, "Agent scope unavailable")
                        await db.execute(delete(agent_links).where(agent_links.c.instruction_id == instruction_id))
                        if target_agents:
                            await db.execute(agent_links.insert(), [
                                {"instruction_id": instruction_id, "data_source_id": aid} for aid in sorted(target_agents)
                            ])
                if existing != target:
                    valid = set(await db.scalars(select(Folder.id).where(Folder.organization_id == build.organization_id,
                                    Folder.deleted_at.is_(None), Folder.id.in_(target))))
                    if valid != target:
                        raise HTTPException(403, "Folder scope unavailable")
                    await db.execute(delete(folder_instructions).where(folder_instructions.c.instruction_id == instruction_id))
                    if target:
                        await db.execute(folder_instructions.insert(), [{"instruction_id":instruction_id, "folder_id":fid}
                                                                        for fid in sorted(target)])
                values["scope_mode"] = v_scope
            if v_text is not None:
                values["text"] = v_text
            if v_title is not None:
                values["title"] = v_title
            # description is nullable and clearable — always sync it to the version's value
            values["description"] = v_description
            if v_kind is not None:
                values["kind"] = v_kind
            if v_load_mode is not None:
                values["load_mode"] = v_load_mode
            # modes/channels are nullable and clearable — always sync to the version's value
            values["applicable_modes"] = v_applicable_modes
            values["applicable_channels"] = v_applicable_channels
            if category is not None:
                values["category"] = category
            # Promotion respects the version's own status: AI tools that want
            # the live row flipped to 'published' on approval set the version
            # status to 'published' explicitly when staging the edit. User and
            # git flows snapshot instruction.status (draft stays draft), so
            # this branch only fires for AI-suggested versions intended to go
            # live.
            if v_status == "published":
                values["status"] = "published"
            # AI suggestions also carry an explicit deactivation: edit_instruction
            # stages the requested status, or the instruction's own status when
            # none was requested (so a text edit never toggles it). User and git
            # builds are excluded — their versions snapshot whatever the row said
            # when the build was forked, and mirroring that would let a stale
            # build silently revert a later Active/Inactive change.
            elif v_status == "draft" and apply_staged_deactivation:
                values["status"] = "draft"
            await db.execute(
                sql_update(Instruction)
                .where(Instruction.id == instruction_id)
                .values(**values)
            )

        await db.commit()

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(build.organization_id),
                action="build.promoted",
                user_id=user_id,
                resource_type="instruction_build",
                resource_id=str(build.id),
                details={"build_number": build.build_number, "title": build.title},
                commit=False,
            )
        except Exception:
            pass

        # Trigger the agent-reliability loop for agents affected by this build.
        # Skip AI-sourced builds: those are produced *by* the reliability loop
        # (and the knowledge harness), so re-triggering on their promotion would
        # recurse. User/git instruction edits are what we want to validate.
        try:
            if trigger_reliability and getattr(build, "source", None) != "ai":
                from app.services.agent_reliability_service import AgentReliabilityService
                AgentReliabilityService().schedule_for_build(
                    organization_id=str(build.organization_id),
                    build_id=str(build.id),
                )
        except Exception:
            pass

        return build
    
    async def publish_build(
        self,
        db: AsyncSession,
        build_id: str,
        user_id: str,
        instruction_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Publish a build with auto-merge support.

        This is the single action to make a build live:
        - Auto-approves if draft/pending
        - Fresh build (base == current main): simple promote
        - Stale build (main changed): auto-merge user's changes onto main
        - Uses last-modified-wins: user's changes overwrite main's for same instruction

        Args:
            instruction_ids: If provided, only include these instructions. Others are removed.
        """
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")

        if build.status == 'rejected':
            raise HTTPException(status_code=400, detail="Cannot publish a rejected build")

        if build.status == 'approved':
            raise HTTPException(status_code=400, detail="Build is already published. Use rollback to revert to a previous build.")

        # Filter build contents if instruction_ids provided
        if instruction_ids is not None:
            await self._filter_build_contents(db, build_id, instruction_ids)
        
        # Auto-approve if needed (reusing existing methods)
        if build.status == 'draft':
            build = await self.submit_build(db, build_id)
        if build.status == 'pending_approval':
            build = await self.approve_build(db, build_id, user_id)
        
        current_main = await self.get_main_build(db, build.organization_id)
        
        # Case 1: Fresh build or no main - simple promote
        if not current_main or not build.base_build_id or build.base_build_id == current_main.id:
            promoted = await self.promote_build(db, build_id, user_id)

            # Audit log for publish
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(build.organization_id),
                    action="build.published",
                    user_id=user_id,
                    resource_type="instruction_build",
                    resource_id=str(build.id),
                    details={"build_number": build.build_number, "merged": False},
                )
            except Exception:
                pass

            return {"build": promoted, "merged": False}
        
        # Case 2: Stale build - compute diff and merge
        user_diff = await self.diff_builds(db, build.base_build_id, build_id)
        
        # Get source build contents for added instructions (need version_ids)
        source_contents = await self.get_build_contents(db, build_id)
        source_map = {c.instruction_id: c for c in source_contents}
        
        # Race condition check
        fresh_main = await self.get_main_build(db, build.organization_id)
        if fresh_main and current_main and fresh_main.id != current_main.id:
            raise HTTPException(status_code=409, detail="Main build changed during deploy, please retry")
        
        # Create merged build from current main (reuses create_build with copy_from_main)
        merged = await self.create_build(
            db, 
            org_id=current_main.organization_id, 
            source='merge', 
            user_id=user_id,
            copy_from_main=True,
        )
        
        # Apply user's additions
        for instruction_id in user_diff['added']:
            content = source_map.get(instruction_id)
            if content:
                await self.add_to_build(db, merged.id, instruction_id, content.instruction_version_id)
        
        # Apply user's modifications (overwrites main's versions)
        for mod in user_diff['modified']:
            await self.add_to_build(db, merged.id, mod['instruction_id'], mod['to_version_id'])
        
        # Apply user's removals
        for instruction_id in user_diff['removed']:
            await self.remove_from_build(db, merged.id, instruction_id)
        
        # Finalize merged build
        merged.status = 'approved'
        merged.approved_by_user_id = user_id
        merged.approved_at = datetime.utcnow()
        await db.commit()
        
        promoted = await self.promote_build(
            db, merged.id, user_id,
            apply_staged_deactivation=(build.source == "ai"),
        )

        logger.info(f"Deployed build {build_id} via auto-merge: +{user_diff['added_count']} ~{user_diff['modified_count']} -{user_diff['removed_count']}")

        # Audit log for publish
        try:
            await audit_service.log(
                db=db,
                organization_id=str(build.organization_id),
                action="build.published",
                user_id=user_id,
                resource_type="instruction_build",
                resource_id=str(build.id),
                details={
                    "build_number": build.build_number,
                    "merged": True,
                    "added": user_diff['added_count'],
                    "modified": user_diff['modified_count'],
                    "removed": user_diff['removed_count'],
                },
            )
        except Exception:
            pass

        return {"build": promoted, "merged": True}
    
    # ==================== Diff ====================
    
    async def diff_builds(
        self,
        db: AsyncSession,
        build_id_a: str,
        build_id_b: str,
    ) -> Dict[str, Any]:
        """
        Compare two builds and return the differences.
        
        Returns:
            {
                "added": [instruction_ids added in B but not in A],
                "removed": [instruction_ids in A but not in B],
                "modified": [{"instruction_id": ..., "from_version": ..., "to_version": ...}],
            }
        """
        # Get contents of both builds
        contents_a = await self.get_build_contents(db, build_id_a)
        contents_b = await self.get_build_contents(db, build_id_b)
        
        # Build lookup maps
        map_a = {c.instruction_id: c for c in contents_a}
        map_b = {c.instruction_id: c for c in contents_b}
        
        ids_a = set(map_a.keys())
        ids_b = set(map_b.keys())
        
        # Calculate differences
        added = list(ids_b - ids_a)
        removed = list(ids_a - ids_b)
        
        modified = []
        for instruction_id in ids_a & ids_b:
            content_a = map_a[instruction_id]
            content_b = map_b[instruction_id]
            if content_a.instruction_version_id != content_b.instruction_version_id:
                modified.append({
                    "instruction_id": instruction_id,
                    "from_version_id": content_a.instruction_version_id,
                    "to_version_id": content_b.instruction_version_id,
                    "from_version_number": content_a.instruction_version.version_number if content_a.instruction_version else None,
                    "to_version_number": content_b.instruction_version.version_number if content_b.instruction_version else None,
                })
        
        return {
            "build_a_id": build_id_a,
            "build_b_id": build_id_b,
            "added": added,
            "removed": removed,
            "modified": modified,
            "added_count": len(added),
            "removed_count": len(removed),
            "modified_count": len(modified),
        }
    
    async def diff_builds_detailed(
        self,
        db: AsyncSession,
        build_id_a: str,
        build_id_b: str,
    ) -> Dict[str, Any]:
        """
        Compare two builds and return detailed differences with full instruction content.
        build_a is the parent/previous build, build_b is the current build.
        
        Returns dict with items containing full text for display and diffing.
        """
        # Get both builds for metadata
        build_a = await self.get_build(db, build_id_a)
        build_b = await self.get_build(db, build_id_b)
        
        if not build_a or not build_b:
            raise HTTPException(status_code=404, detail="One or both builds not found")
        
        # Get contents of both builds
        contents_a = await self.get_build_contents(db, build_id_a)
        contents_b = await self.get_build_contents(db, build_id_b)
        
        # Build lookup maps
        map_a = {c.instruction_id: c for c in contents_a}
        map_b = {c.instruction_id: c for c in contents_b}
        
        ids_a = set(map_a.keys())
        ids_b = set(map_b.keys())
        
        items = []
        
        # Added instructions (in B but not in A)
        for instruction_id in (ids_b - ids_a):
            content = map_b[instruction_id]
            version = content.instruction_version
            instruction = content.instruction
            
            # Get category from version (category_ids) or instruction
            category = None
            if version and version.category_ids:
                category = version.category_ids[0] if isinstance(version.category_ids, list) and version.category_ids else version.category_ids
            elif instruction:
                category = instruction.category
            
            items.append({
                "instruction_id": instruction_id,
                "change_type": "added",
                "title": version.title if version else (instruction.title if instruction else None),
                "text": version.text if version else (instruction.text if instruction else ""),
                "category": category,
                "source_type": instruction.source_type if instruction else None,
                "status": version.status if version else (instruction.status if instruction else None),
                "load_mode": version.load_mode if version else (instruction.load_mode if instruction else None),
                "to_version_id": content.instruction_version_id,
                "to_version_number": version.version_number if version else None,
            })
        
        # Removed instructions (in A but not in B)
        for instruction_id in (ids_a - ids_b):
            content = map_a[instruction_id]
            version = content.instruction_version
            instruction = content.instruction
            
            # Get category from version (category_ids) or instruction
            category = None
            if version and version.category_ids:
                category = version.category_ids[0] if isinstance(version.category_ids, list) and version.category_ids else version.category_ids
            elif instruction:
                category = instruction.category
            
            items.append({
                "instruction_id": instruction_id,
                "change_type": "removed",
                "title": version.title if version else (instruction.title if instruction else None),
                "text": version.text if version else (instruction.text if instruction else ""),
                "category": category,
                "source_type": instruction.source_type if instruction else None,
                "status": version.status if version else (instruction.status if instruction else None),
                "load_mode": version.load_mode if version else (instruction.load_mode if instruction else None),
                "from_version_id": content.instruction_version_id,
                "from_version_number": version.version_number if version else None,
            })
        
        # Modified instructions (in both, but different versions)
        for instruction_id in (ids_a & ids_b):
            content_a = map_a[instruction_id]
            content_b = map_b[instruction_id]
            if content_a.instruction_version_id != content_b.instruction_version_id:
                version_a = content_a.instruction_version
                version_b = content_b.instruction_version
                instruction = content_b.instruction
                
                # Compute which fields changed
                changed_fields = []
                references_added = 0
                references_removed = 0
                if version_a and version_b:
                    if version_a.text != version_b.text:
                        changed_fields.append('text')
                    if version_a.title != version_b.title:
                        changed_fields.append('title')
                    if version_a.status != version_b.status:
                        changed_fields.append('status')
                    if None not in (version_a.kind, version_b.kind) and version_a.kind != version_b.kind:
                        changed_fields.append('kind')
                    if version_a.load_mode != version_b.load_mode:
                        changed_fields.append('load_mode')
                    if (version_a.applicable_modes or []) != (version_b.applicable_modes or []):
                        changed_fields.append('applicable_modes')
                    if (version_a.applicable_channels or []) != (version_b.applicable_channels or []):
                        changed_fields.append('applicable_channels')
                    if version_a.category_ids != version_b.category_ids:
                        changed_fields.append('category')
                    
                    # Check references changes
                    refs_a = set()
                    refs_b = set()
                    if version_a.references_json:
                        refs_a = {(r.get('object_type'), r.get('object_id')) for r in version_a.references_json}
                    if version_b.references_json:
                        refs_b = {(r.get('object_type'), r.get('object_id')) for r in version_b.references_json}
                    
                    if refs_a != refs_b:
                        changed_fields.append('references')
                        references_added = len(refs_b - refs_a)
                        references_removed = len(refs_a - refs_b)
                
                # Get category values
                category_a = None
                category_b = None
                if version_a and version_a.category_ids:
                    category_a = version_a.category_ids[0] if isinstance(version_a.category_ids, list) and version_a.category_ids else version_a.category_ids
                if version_b and version_b.category_ids:
                    category_b = version_b.category_ids[0] if isinstance(version_b.category_ids, list) and version_b.category_ids else version_b.category_ids
                elif instruction:
                    category_b = instruction.category
                
                items.append({
                    "instruction_id": instruction_id,
                    "change_type": "modified",
                    "title": version_b.title if version_b else (instruction.title if instruction else None),
                    "text": version_b.text if version_b else (instruction.text if instruction else ""),
                    "previous_text": version_a.text if version_a else None,
                    "previous_title": version_a.title if version_a else None,
                    "category": category_b,
                    "previous_category": category_a,
                    "source_type": instruction.source_type if instruction else None,
                    "status": version_b.status if version_b else (instruction.status if instruction else None),
                    "previous_status": version_a.status if version_a else None,
                    "load_mode": version_b.load_mode if version_b else (instruction.load_mode if instruction else None),
                    "previous_load_mode": version_a.load_mode if version_a else None,
                    "changed_fields": changed_fields if changed_fields else None,
                    "references_added": references_added if references_added else None,
                    "references_removed": references_removed if references_removed else None,
                    "from_version_id": content_a.instruction_version_id,
                    "to_version_id": content_b.instruction_version_id,
                    "from_version_number": version_a.version_number if version_a else None,
                    "to_version_number": version_b.version_number if version_b else None,
                })
        
        added_count = len([i for i in items if i["change_type"] == "added"])
        modified_count = len([i for i in items if i["change_type"] == "modified"])
        removed_count = len([i for i in items if i["change_type"] == "removed"])
        
        return {
            "build_a_id": build_id_a,
            "build_b_id": build_id_b,
            "build_a_number": build_a.build_number,
            "build_b_number": build_b.build_number,
            "items": items,
            "added_count": added_count,
            "modified_count": modified_count,
            "removed_count": removed_count,
        }
    
    # ==================== Rollback ====================
    
    async def rollback_to_build(
        self,
        db: AsyncSession,
        target_build_id: str,
        org_id: str,
        user_id: str,
    ) -> InstructionBuild:
        """
        Rollback by creating a new build that copies from an older approved build.
        
        This creates a new build with:
        - New build_number (next in sequence)
        - source='rollback' to distinguish from regular builds
        - All contents copied from the target build
        - Auto-approved and promoted to main
        
        This provides clear audit trail of when rollbacks happened.
        
        Note: The target build must be in 'approved' status.
        """
        target_build = await self.get_build(db, target_build_id)
        if not target_build:
            raise HTTPException(status_code=404, detail="Build not found")
        
        if target_build.organization_id != org_id:
            raise HTTPException(status_code=403, detail="Build does not belong to this organization")
        
        if target_build.status != 'approved':
            raise HTTPException(
                status_code=400, 
                detail=f"Can only rollback to approved builds (current status: {target_build.status})"
            )
        
        # === Restore soft-deleted instructions that are in the target build ===
        # This makes delete reversible via rollback
        target_contents = await self.get_build_contents(db, target_build_id)
        instruction_ids_to_restore = [c.instruction_id for c in target_contents]
        
        if instruction_ids_to_restore:
            # Clear deleted_at for any instructions in the target build that were soft-deleted
            result = await db.execute(
                sql_update(Instruction)
                .where(
                    and_(
                        Instruction.id.in_(instruction_ids_to_restore),
                        Instruction.deleted_at != None
                    )
                )
                .values(deleted_at=None)
            )
            restored_count = result.rowcount
            if restored_count > 0:
                logger.info(f"Rollback: restored {restored_count} soft-deleted instructions")
        
        # Create a new build with source='rollback' (don't copy from main)
        new_build = await self.create_build(
            db, 
            org_id, 
            source='rollback',
            user_id=user_id,
            copy_from_main=False,  # Don't copy from current main
        )
        
        # Copy contents from the TARGET build (not main)
        copied = await self._copy_build_contents(db, target_build_id, new_build.id)
        logger.info(f"Rollback: copied {copied} instructions from build {target_build_id} to new build {new_build.id}")
        
        # Auto-approve and promote the new build
        new_build.status = 'approved'
        new_build.approved_by_user_id = user_id
        new_build.approved_at = datetime.utcnow()
        await db.commit()
        await db.refresh(new_build)

        # Audit log for rollback
        try:
            await audit_service.log(
                db=db,
                organization_id=str(org_id),
                action="build.rollback",
                user_id=user_id,
                resource_type="instruction_build",
                resource_id=str(new_build.id),
                details={
                    "build_number": new_build.build_number,
                    "rollback_to_build_id": str(target_build_id),
                    "rollback_to_build_number": target_build.build_number,
                },
            )
        except Exception:
            pass

        # Promote to main
        return await self.promote_build(db, new_build.id, user_id)
    
    # ==================== Helpers ====================
    
    async def _get_next_build_number(self, db: AsyncSession, org_id: str) -> int:
        """Reserve the next build number for this transaction, without waiting.

        A build written by a transaction that is still open (a git sync stays in
        one for minutes) is invisible here, so the highest number alone would be
        handed out twice. On PostgreSQL each number is claimed with a lock its
        transaction holds to the end; a claimed one is skipped.
        """
        highest = select(func.max(InstructionBuild.build_number)).where(InstructionBuild.organization_id == org_id)
        if db.bind.dialect.name != "postgresql":
            # Any write takes SQLite's single-writer lock.
            await db.execute(sql_update(InstructionBuild).where(InstructionBuild.id == "").values(is_main=False))
            return (await db.scalar(highest) or 0) + 1
        number = (await db.scalar(highest) or 0) + 1
        while True:
            claimed = await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k, 0))"),
                                      {"k": f"build:{org_id}:{number}"})
            # Read again once claimed: the claim may have been free because the
            # build that held it has been committed since.
            used = await db.scalar(highest) or 0 if claimed else 0
            if claimed and used < number:
                return number
            number = max(number, used) + 1
    
    async def update_build_stats(
        self,
        db: AsyncSession,
        build_id: str,
        added: int = 0,
        modified: int = 0,
        removed: int = 0,
    ) -> InstructionBuild:
        """Update build statistics."""
        build = await self.get_build(db, build_id)
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")
        
        build.added_count = added
        build.modified_count = modified
        build.removed_count = removed
        build.total_instructions = added + modified  # Active instructions
        
        await db.commit()
        await db.refresh(build)
        return build
    
    async def update_build_title(
        self,
        db: AsyncSession,
        build_id: str,
        title: Optional[str] = None,
    ) -> None:
        """
        Update build title. If title is None, auto-generate from stats.
        Called after changes to keep the title in sync.
        """
        build = await self.get_build(db, build_id)
        if not build:
            return
        
        if title:
            build.title = title
        else:
            build.title = _generate_build_title(
                source=build.source,
                added=build.added_count,
                modified=build.modified_count,
                removed=build.removed_count,
                branch=build.branch,
            )
        
        await db.commit()
