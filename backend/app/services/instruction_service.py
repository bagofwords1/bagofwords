import asyncio

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, lazyload
from sqlalchemy import and_, or_
from typing import List, Optional, Any, Dict
from fastapi import HTTPException

from app.models.instruction import (
    Instruction,
    instruction_data_source_association,
)

from app.ai.agents.suggest_instructions.suggest_instructions import SuggestInstructions
from app.models.data_source import DataSource
from app.models.data_source_membership import DataSourceMembership, PRINCIPAL_TYPE_USER  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (data_source_membership)
from app.models.metadata_resource import MetadataResource
from app.models.datasource_table import DataSourceTable
from app.models.user import User
from app.models.organization import Organization
from app.models.instruction_label import InstructionLabel
from app.schemas.instruction_schema import (
    InstructionCreate, 
    InstructionUpdate, 
    InstructionSchema,
    InstructionListSchema,
)
from app.schemas.user_schema import UserSchema
from app.schemas.instruction_analysis_schema import (
    InstructionAnalysisRequest,
    InstructionAnalysisResponse,
    ImpactEstimation,
    RelatedInstructionItem,
    RelatedInstructions,
    RelatedResourceItem,
    RelatedResources,
)

from app.schemas.instruction_reference_schema import InstructionReferenceSchema
from app.services.instruction_reference_service import InstructionReferenceService
from app.services.llm_service import LLMService
from app.services.build_service import BuildService
from app.services.instruction_version_service import InstructionVersionService
from app.services.organization_settings_service import OrganizationSettingsService
from app.dependencies import async_session_maker
from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder
from app.core.main_build import resolve_main_build_id
from app.core.telemetry import telemetry
from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.errors.redact import describe_for_log
from app.models.completion import Completion
from app.models.report import Report
from sqlalchemy import select, func, literal, update as sql_update
from app.models.instruction_build import InstructionBuild
from app.models.instruction_version import InstructionVersion
import re
from datetime import datetime, timedelta
import logging

logger = logging.getLogger(__name__)

# Caps how many tracked-change rebases run at once. They are CPU-bound Python,
# so an unbounded burst (several people opening instructions together) would
# saturate the worker even from a thread. Small on purpose.
_HUNK_CPU = asyncio.Semaphore(2)

# Sentinel key for the "settled" marker rows stored in a build's rejected_hunks
# (see _settle_resolved_suggestion_rows). Real hunk keys are 16-char sha1 hex,
# so this can never collide with one.
SETTLED_HUNK_KEY = "__settled__"
# Stamped on a suggestion build when the instruction it proposes a change to is
# DELETED. Unlike SETTLED_HUNK_KEY this binds no versions: the instruction is
# gone, so there is no main text left to be right or wrong about, and the marker
# must never expire (a re-evaluated row would resurrect a deleted instruction's
# "pending review" badge forever -- the org-wide sweep reads builds only and
# never sees Instruction.deleted_at).
VOIDED_HUNK_KEY = "__voided__"


async def _resolve_reference_data_source(db, data_source_id, organization_id):
    """Display fields for the agent an instruction reference points at.

    Returns None when the agent is gone. Loads every connection in the
    relationship's order so ``data_source_icon_token`` matches the icon the same
    agent shows in the agents explorer and the data tools — the two call sites
    this replaces each took one unordered join row, so a multi-connection agent
    could get a different icon here than anywhere else.
    """
    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection
    from app.schemas.agent_icon import resolve_agent_icon_token

    rows = await db.execute(
        select(DataSource.name, DataSource.icon, Connection.type, Connection.config)
        .select_from(DataSource)
        .outerjoin(domain_connection, domain_connection.c.data_source_id == DataSource.id)
        .outerjoin(Connection, domain_connection.c.connection_id == Connection.id)
        .where(DataSource.id == data_source_id, DataSource.organization_id == organization_id)
        .order_by(Connection.created_at, Connection.id)
    )
    found = rows.all()
    if not found:
        return None

    name, icon = found[0][0], found[0][1]
    # outerjoin yields one all-NULL connection row for an agent with none.
    conns = [{"type": r[2], "config": r[3]} for r in found if r[2] is not None]
    return {
        "data_source_name": name,
        "data_source_type": conns[0]["type"] if conns else None,
        "data_source_icon": icon,
        "data_source_icon_token": resolve_agent_icon_token(icon, conns),
    }


def unassigned_targeted_clause():
    """A targeted rule with no agent and no folder left (its agent was deleted,
    or it lost its last folder): it applies to nobody, and no agent or folder
    view lists it. Only org-level instruction managers see it, so they can
    re-attach or delete it."""
    from app.models.folder import folder_instructions
    return and_(
        Instruction.scope_mode == "targeted",
        ~Instruction.data_sources.any(),
        ~Instruction.id.in_(select(folder_instructions.c.instruction_id)),
    )


async def can_see_unassigned(db, current_user, organization) -> bool:
    from app.core.permission_resolver import resolve_permissions
    rights = await resolve_permissions(db, str(current_user.id), str(organization.id))
    return rights.has_org_permission("manage_instructions")


class InstructionService:
    def __init__(self):
        self.reference_service = InstructionReferenceService()
        self.llm_service = LLMService()
        self.build_service = BuildService()
        self.version_service = InstructionVersionService()
    
    async def create_instruction(
        self,
        db: AsyncSession,
        instruction_data: InstructionCreate,
        current_user: User,
        organization: Organization,
        force_global: bool = False,
        build = None,  # Optional: use existing build instead of creating new one
        auto_finalize: bool = True,  # If False, skip auto-finalization (for batching)
        agent_execution_id: str = None,  # Optional: link instruction to agent execution (for training mode)
        version_status_override: Optional[str] = None,  # AI flows pass 'published' to flip the live row on build promotion
        evidence: Optional[str] = None,  # AI flows: brief provenance note stored on the staged version
        folder_id: Optional[str] = None,
        target_folder_ids: Optional[List[str]] = None,
    ) -> InstructionSchema:
        """Create a new instruction. Approval workflow is handled by builds, not instruction status."""
        
        # Get user permissions for auto-publish check
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        
        # Validate data sources if provided
        if instruction_data.data_source_ids:
            await self._validate_data_sources(db, instruction_data.data_source_ids, organization)

        # Validate labels if provided
        if getattr(instruction_data, "label_ids", None):
            await self._validate_labels(db, instruction_data.label_ids, organization)

        # Convert enum strings coming from the API and extract their values
        raw = instruction_data.model_dump(exclude={'data_source_ids', 'references', 'label_ids'})
        instruction = Instruction(**raw)
        placements = list(dict.fromkeys(([folder_id] if folder_id else []) + (target_folder_ids or [])))
        instruction.owner_folder_id = folder_id
        instruction.scope_mode = "targeted" if placements or instruction_data.data_source_ids else "global"
        instruction.user_id = current_user.id
        instruction.organization_id = organization.id
        if agent_execution_id:
            instruction.agent_execution_id = agent_execution_id
        
        # SIMPLIFIED: All instructions are "published" (content ready)
        # Approval workflow is handled by builds, not instruction status
        # - Non-admin: build stays in pending_approval for admin review
        # - Admin: build auto-approved and promoted to main
        instruction.status = instruction_data.status or "published"
        if placements and instruction.status == "published":
            # Until promotion, a pending folder rule must be invisible even to
            # readers that consult live rows instead of build snapshots.
            instruction.status = "draft"
            version_status_override = "published"
        # Leave private_status and global_status as NULL (deprecated)

        # Skills always use 'intelligent' (smart) retrieval — enforce server-side
        # so the load_mode can never drift to 'always'/'disabled' for a skill.
        self._enforce_skill_load_mode(instruction)

        db.add(instruction)
        if placements:
            from app.models.folder import folder_instructions
            await db.flush()
            await db.execute(folder_instructions.insert(), [
                {"folder_id": fid, "instruction_id": instruction.id} for fid in placements
            ])
        await db.commit()
        # Refresh ID + any relationships that will be set below
        refresh_attrs = ['id']
        if instruction_data.data_source_ids:
            refresh_attrs.append('data_sources')
        if getattr(instruction_data, "label_ids", None):
            refresh_attrs.append('labels')
        await db.refresh(instruction, refresh_attrs)

        # Associate with data sources if provided
        if instruction_data.data_source_ids:
            await self._associate_data_sources(db, instruction, instruction_data.data_source_ids)

        # Associate with labels if provided
        if getattr(instruction_data, "label_ids", None):
            await self._associate_labels(db, instruction, instruction_data.label_ids)

        # Handle references if provided
        if getattr(instruction_data, "references", None) is not None:
            # Pass data source IDs for validation (empty list means all data sources)
            ds_ids = instruction_data.data_source_ids if instruction_data.data_source_ids else None
            await self.reference_service.replace_for_instruction(db, instruction.id, instruction_data.references or [], organization, ds_ids)
            await db.commit()  # Commit the references
        
        # === Build System Integration ===
        # Create version and add to build for ALL instructions (including draft/suggested)
        #
        # Capture the instruction id as a plain string up front. If a build step
        # fails and we roll back, the ORM objects become expired — touching any
        # attribute (even for a log line) would trigger an implicit lazy load on
        # a dead transaction and blow up with MissingGreenlet. Plain strings are
        # safe to use after a rollback.
        instr_id = str(instruction.id)
        finalize_error = None
        try:
            # Re-fetch instruction with relationships for version creation
            await db.refresh(instruction, ['data_sources', 'labels', 'references'])

            # Create the first version
            version = await self.version_service.create_version(
                db, instruction, user_id=current_user.id,
                status_override=version_status_override,
                evidence=evidence,
            )

            # Update instruction's current version
            instruction.current_version_id = version.id

            # Use provided build or get/create a draft build for user changes
            target_build = build
            if target_build is None:
                target_build = await self.build_service.get_or_create_draft_build(
                    db, organization.id, source='user', user_id=current_user.id
                )
            version_id = str(version.id)
            target_build_id = str(target_build.id)

            # Add the version to the build
            await self.build_service.add_to_build(
                db, target_build_id, instr_id, version_id
            )

            await db.commit()

            # Auto-finalize unless explicitly disabled (for batching scenarios).
            # When disabled (agent batching), the session-end flow finalizes later,
            # so there's nothing to fail here.
            if auto_finalize:
                finalized = await self._auto_finalize_build(db, target_build, current_user, user_permissions)
            else:
                finalized = True

            logger.info(f"Created version {version_id} for instruction {instr_id}, added to build {target_build_id}")
        except Exception as e:
            if isinstance(e, HTTPException):
                finalize_error = e
            logger.warning("Failed to create version for instruction %s: %s", instr_id, describe_for_log(e))
            # Roll back so the session is clean for the cleanup/return below.
            try:
                await db.rollback()
            except Exception:
                pass
            finalized = False

        # If a synchronous create couldn't be made live — e.g. a concurrent
        # long-running transaction (the agent's shared session, or a leaked one)
        # held the shared ``instruction_builds`` lock until ``lock_timeout``
        # fired — don't leave a half-created instruction stranded in a build
        # that will never reach main (it would be invisible in the list, which
        # is the reported "instruction was not created" symptom). Soft-delete it
        # and signal a fast, retryable error instead of hanging or 500-ing.
        if not finalized:
            try:
                orphan = await db.get(Instruction, instr_id)
                if orphan is not None and orphan.deleted_at is None:
                    orphan.deleted_at = datetime.utcnow()
                    await db.commit()
            except Exception:
                try:
                    await db.rollback()
                except Exception:
                    pass
            if finalize_error is not None:
                raise finalize_error
            raise HTTPException(
                status_code=503,
                detail=(
                    "Could not save the instruction because the instruction store "
                    "is busy with another update. Please try again."
                ),
            )

        # Re-fetch instruction fresh with eager loading. This is also our
        # recovery point if a (non-fatal) build failure rolled the session back
        # above: re-reading by id rebinds clean ORM state so the lines below
        # (telemetry/audit/return) never touch an expired object on a dead
        # transaction.
        fresh_instruction = await db.execute(
            select(Instruction)
            .options(
                selectinload(Instruction.user),
                selectinload(Instruction.data_sources).options(
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.primary_instruction),
                ),
                selectinload(Instruction.reviewed_by),
                selectinload(Instruction.references),
                selectinload(Instruction.labels),
            )
            .where(Instruction.id == instr_id)
        )
        instruction = fresh_instruction.scalar_one()

        # Telemetry: emit minimal, non-PII metadata using existing fields only
        try:
            refs = getattr(instruction_data, "references", None) or []
            await telemetry.capture(
                "instruction_created",
                {
                    "instruction_id": str(instruction.id),
                    "status": instruction.status,
                    "category": getattr(instruction, "category", None),
                    "is_seen": bool(getattr(instruction, "is_seen", False)),
                    "text_words_length": len((instruction.text.split() or [])),
                    "num_data_sources": len(instruction_data.data_source_ids or []),
                    "num_references_total": len(refs),
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            # Never fail the request due to telemetry
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="instruction.created",
                user_id=str(current_user.id),
                resource_type="instruction",
                resource_id=str(instruction.id),
                details={"title": instruction.title, "category": instruction.category},
            )
        except Exception:
            pass

        return await self._instruction_to_schema_with_references(
            db, instruction, organization=organization, current_user=current_user,
        )
    
    async def analyze_instruction(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        request: InstructionAnalysisRequest,
    ) -> InstructionAnalysisResponse:
        """Naive analysis for instruction text with no external dependencies."""
        include = set(request.include or ["impact", "related_instructions"])
        meta: dict = {}
        started_at = datetime.utcnow()

        # 1) Tokenize instruction text (very naive)
        tokens = self._tokenize_text(request.text)
        if not tokens:
            impact = ImpactEstimation(score=0.0, prompts=[])
            result = InstructionAnalysisResponse(impact=impact if "impact" in include else None, meta={"took_ms": 0})
            return result

        impact_result: ImpactEstimation | None = None
        related_instructions_result: RelatedInstructions | None = None
        related_resources_result: RelatedResources | None = None

        # 2) Impact estimation via completions prompts
        if "impact" in include:
            impact_result = await self._compute_naive_impact(db, organization, tokens, request)

        # 3) Related instructions (permissions respected via existing query)
        if "related_instructions" in include:
            rel_insts_response = await self.get_instructions(
                db=db,
                organization=organization,
                current_user=current_user,
                skip=0,
                limit=500,
                include_own=True,
                include_drafts=False,
                include_archived=False,
                include_hidden=False,
            )
            # Extract items from paginated response
            rel_insts = rel_insts_response.get("items", [])
            # Naive token filter similar to prompts matching
            def text_matches(s: Optional[str]) -> bool:
                text_l = (s or "").lower()
                for t in tokens:
                    if t in text_l:
                        return True
                return False
            filtered = []
            since_dt = None
            if request.created_since_days and request.created_since_days > 0:
                since_dt = datetime.utcnow() - timedelta(days=request.created_since_days)
            for it in rel_insts:
                if since_dt and getattr(it, "created_at", None) and it.created_at and it.created_at < since_dt:
                    continue
                if text_matches(it.text):
                    filtered.append(it)
            # Exclude the same instruction if analyzing an existing one
            exclude_id = (request.instruction_id or "").strip()
            # Do NOT fallback to the full list when no matches; return empty when nothing is relevant
            base_candidates = filtered
            candidates = [it for it in base_candidates if not exclude_id or str(it.id) != exclude_id]
            ranked = self._rank_related_instructions(tokens, candidates)
            top_k = ranked[: max(0, request.limits.instructions)]
            items = [
                RelatedInstructionItem(
                    id=i.id,
                    text=i.text,
                    status=i.status,
                    createdByName=(getattr(i.user, "name", None) or getattr(i.user, "email", None) or None) if getattr(i, "user", None) else None,
                )
                for i in top_k
            ]
            related_instructions_result = RelatedInstructions(count=len(ranked), items=items, tokens=list(tokens))

        # 4) Related metadata resources (very naive name contains)
        if "resources" in include:
            # Use simple LIKE matching against MetadataResource name/path for current org
            query = (
                select(MetadataResource)
                .join(DataSource, MetadataResource.data_source_id == DataSource.id)
                .where(DataSource.organization_id == organization.id)
            )
            # Build OR of name/path ILIKE for tokens
            like_clauses = []
            for t in tokens:
                like = f"%{t}%"
                like_clauses.append(MetadataResource.name.ilike(like))
                like_clauses.append(MetadataResource.path.ilike(like))
            if like_clauses:
                query = query.where(or_(*like_clauses))
            query = query.limit(max(0, request.limits.resources))
            result = await db.execute(query)
            resources = result.scalars().all()
            items = [
                RelatedResourceItem(
                    id=str(r.id),
                    name=r.name,
                    resource_type=r.resource_type,
                    path=r.path,
                    description=getattr(r, "description", None),
                    sql_content=getattr(r, "sql_content", None),
                    raw_data=getattr(r, "raw_data", None),
                    columns=getattr(r, "columns", None),
                    depends_on=getattr(r, "depends_on", None),
                )
                for r in resources
            ]
            related_resources_result = RelatedResources(count=len(items), items=items)

        took_ms = int((datetime.utcnow() - started_at).total_seconds() * 1000)
        meta["took_ms"] = took_ms

        return InstructionAnalysisResponse(
            impact=impact_result,
            related_instructions=related_instructions_result,
            resources=related_resources_result,
            meta=meta,
        )

    async def _compute_naive_impact(
        self,
        db: AsyncSession,
        organization: Organization,
        tokens: set[str],
        request: InstructionAnalysisRequest,
    ) -> ImpactEstimation:
        """Compute naive impact: matched_prompts / total_prompts using simple substring checks in Python."""
        # Build base query: completions in this org with prompt.content present
        base_q = (
            select(Completion)
            .join(Report, Completion.report_id == Report.id)
            .where(
                and_(
                    Report.organization_id == organization.id,
                )
            )
            .order_by(Completion.created_at.desc())
            .limit(max(100, min(10000, request.max_prompts_scan)))
        )
        # Date filter
        if request.created_since_days and request.created_since_days > 0:
            since = datetime.utcnow() - timedelta(days=request.created_since_days)
            base_q = base_q.where(Completion.created_at >= since)

        result = await db.execute(base_q)
        completions = result.scalars().all()

        # Count prompts and matches
        total_prompts = 0
        matched_prompts = 0
        sample_prompts: list[dict] = []
        token_list = list(tokens)

        def content_matches(text: str) -> bool:
            text_l = (text or "").lower()
            for t in token_list:
                if t in text_l:
                    return True
            return False

        for c in completions:
            try:
                prompt_obj = c.prompt or {}
                content = ""
                if isinstance(prompt_obj, dict):
                    content = prompt_obj.get("content") or ""
                elif isinstance(prompt_obj, str):
                    content = prompt_obj
                else:
                    content = ""
                if content:
                    total_prompts += 1
                    if content_matches(content):
                        matched_prompts += 1
                        if len(sample_prompts) < max(0, request.limits.prompts):
                            sample_prompts.append({"content": content, "created_at": getattr(c, "created_at", None)})
            except Exception:
                # Ignore malformed prompts
                continue

        score = 0.0 if total_prompts == 0 else min(1.0, matched_prompts / total_prompts)
        return ImpactEstimation(
            score=round(score, 4),
            prompts=sample_prompts,
            matched_count=matched_prompts,
            total_count=total_prompts,
        )

    def _tokenize_text(self, text: str) -> set[str]:
        """Very naive tokenizer; lowercase, split on non-alphanum, drop short and common stopwords."""
        s = (text or "").lower()
        raw = re.split(r"[^a-z0-9_.]+", s)
        stop = {"the", "a", "an", "of", "and", "for", "to", "in", "by", "with", "on", "is", "are", "be", "this", "that"}
        tokens = {t for t in raw if t and len(t) >= 3 and t not in stop}
        return tokens

    def _rank_related_instructions(self, tokens: set[str], items: List[InstructionListSchema]) -> List[InstructionListSchema]:
        """Rank by naive Jaccard similarity on tokens within text."""
        def jaccard(a: set[str], b: set[str]) -> float:
            u = len(a | b)
            return 0.0 if u == 0 else len(a & b) / u
        scored: list[tuple[float, InstructionListSchema]] = []
        for it in items:
            t = self._tokenize_text(it.text or "")
            scored.append((jaccard(tokens, t), it))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [it for _, it in scored]

    async def get_instructions(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        skip: int = 0,
        limit: int = 50,
        status: Optional[str] = None,
        kind: Optional[str] = None,
        categories: Optional[List[str]] = None,
        include_own: bool = True,
        include_drafts: bool = False,
        include_archived: bool = False,
        include_hidden: bool = False,
        user_id: Optional[str] = None,
        data_source_ids: Optional[List[str]] = None,
        source_types: Optional[List[str]] = None,
        load_modes: Optional[List[str]] = None,
        label_ids: Optional[List[str]] = None,
        search: Optional[str] = None,
        build_id: Optional[str] = None,
        include_global: bool = True,
        global_only: bool = False,
        pending_only: bool = False,
        light: bool = False,
        live: Optional[bool] = True,
        session_scope: bool = False,
        folder_id: Optional[str] = None,
        include_unassigned: bool = False,
    ) -> dict:
        """Get instructions with clean permission-based filtering. Returns paginated response.

        include_unassigned: also list targeted rules with no agent or folder (they
        apply to nobody) for org instruction managers, so the All-instructions view
        can clean them up. Off for every other caller: agent tools, MCP and the
        world graph must never treat such a rule as live guidance.
        
        By default, loads instructions from the main build (is_main=True).
        Pass build_id to load from a specific build instead.
        """
        
        user_permissions = await self._get_user_permissions(db, current_user, organization)

        # Build the query conditions cleanly
        conditions = []
        
        # Add user's own instructions
        if include_own:
            conditions.append(self._get_own_instructions_condition(current_user.id))
        
        # Add others' instructions based on permissions
        others_condition = self._get_others_instructions_condition(
            current_user.id, 
            user_permissions, 
            include_drafts, 
            include_archived, 
            include_hidden
        )
        if others_condition is not None:
            conditions.append(others_condition)
        
        # Handle admin user filtering
        if user_id and self._can_filter_by_user(user_permissions):
            conditions = [Instruction.user_id == user_id]
        
        # Execute query with new filters
        return await self._execute_instructions_query(
            db, organization, conditions, status, categories, skip, limit,
            data_source_ids, source_types, load_modes, label_ids, search,
            build_id=build_id, include_global=include_global,
            current_user=current_user, kind=kind, global_only=global_only,
            pending_only=pending_only, light=light, live=live, session_scope=session_scope, folder_id=folder_id,
            include_unassigned=include_unassigned,
        )

    async def _visible_main_build_conditions(self, db, organization, current_user):
        """Base WHERE conditions shared by the counts query and the list:
        org-scoped, not deleted, in the main build, and visible to the caller
        (global, or attached to a member/public data source). Mirrors
        `_execute_instructions_query` so counts never disagree with the list."""
        from app.models.build_content import BuildContent
        from app.core.permission_resolver import get_member_data_source_ids

        conditions = [
            Instruction.organization_id == organization.id,
            Instruction.deleted_at == None,  # noqa: E711
        ]
        main_build_id = await resolve_main_build_id(db, str(organization.id))
        if main_build_id:
            conditions.append(Instruction.id.in_(
                select(BuildContent.instruction_id).where(BuildContent.build_id == main_build_id)
            ))
        if current_user is not None:
            member_ds_ids = await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
            public_ds_subq = select(DataSource.id).where(and_(
                DataSource.organization_id == organization.id,
                DataSource.is_public == True,  # noqa: E712
            ))
            from app.services.folder_knowledge import visible_instruction_folders
            visible_clauses = [Instruction.data_sources.any(DataSource.id.in_(public_ds_subq)),
                               await visible_instruction_folders(db, organization, current_user)]
            if member_ds_ids:
                visible_clauses.append(Instruction.data_sources.any(DataSource.id.in_(member_ds_ids)))
            if await can_see_unassigned(db, current_user, organization):
                visible_clauses.append(unassigned_targeted_clause())
            conditions.append(or_((~Instruction.data_sources.any() & (Instruction.scope_mode == "global")), *visible_clauses))
            # Others' drafts and hidden rows: the list leaves them out for anyone
            # who does not manage instructions.
            conditions.append(or_(
                self._get_own_instructions_condition(current_user.id),
                self._get_others_instructions_condition(
                    current_user.id, await self._get_user_permissions(db, current_user, organization),
                    include_drafts=True, include_archived=True, include_hidden=False,
                ),
            ))
        return conditions

    async def _visible_pending_instruction_ids(self, db, organization, current_user, pending_ids: set) -> set:
        """Re-scope the pending sweep's output through the same instruction-row
        filters the "Pending changes" list applies (GET /instructions?pending_only=
        true with include_own/include_drafts/include_archived, as the explorer
        sends it). The sweep (get_pending_change_instruction_ids) reads builds and
        versions only — it knows nothing about instruction rows — so without this
        cut the "N pending" badge counts rows that view can never return: a
        soft-deleted instruction whose suggestion build is still live, one
        attached to a private agent the caller isn't a member of, or another
        user's hidden/is_seen=False row."""
        from app.core.permission_resolver import get_member_data_source_ids

        if not pending_ids:
            return set()
        conditions = [
            Instruction.id.in_([str(i) for i in pending_ids]),
            Instruction.organization_id == organization.id,
            Instruction.deleted_at == None,  # noqa: E711
        ]
        if current_user is not None:
            member_ds_ids = await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
            public_ds_subq = select(DataSource.id).where(and_(
                DataSource.organization_id == organization.id,
                DataSource.is_public == True,  # noqa: E712
            ))
            from app.services.folder_knowledge import visible_instruction_folders
            visible_clauses = [Instruction.data_sources.any(DataSource.id.in_(public_ds_subq)),
                               await visible_instruction_folders(db, organization, current_user)]
            if member_ds_ids:
                visible_clauses.append(Instruction.data_sources.any(DataSource.id.in_(member_ds_ids)))
            if await can_see_unassigned(db, current_user, organization):
                visible_clauses.append(unassigned_targeted_clause())
            conditions.append(or_((~Instruction.data_sources.any() & (Instruction.scope_mode == "global")), *visible_clauses))
            user_permissions = await self._get_user_permissions(db, current_user, organization)
            conditions.append(or_(
                self._get_own_instructions_condition(current_user.id),
                self._get_others_instructions_condition(
                    current_user.id, user_permissions,
                    include_drafts=True, include_archived=True, include_hidden=False,
                ),
            ))
        return {str(i) for i in (await db.execute(
            select(Instruction.id).where(and_(*conditions))
        )).scalars().all()}

    async def get_instruction_counts(self, db, organization, current_user) -> dict:
        """Aggregate counts that drive the /agents tree badges WITHOUT hydrating
        rows: global, skills, total pending, plus per-agent count and per-agent
        pending dot. Same visibility rules as the list, so the numbers match what
        a lazy per-agent fetch would return."""
        assoc = instruction_data_source_association
        base = await self._visible_main_build_conditions(db, organization, current_user)

        # Main-build visible instruction ids per surface (as id sets, so pending
        # ids can be unioned in below without double-counting ones already live).
        global_ids = set((await db.execute(
            select(Instruction.id).where(and_(
                *base,
                (~Instruction.data_sources.any() & (Instruction.scope_mode == "global")),
                # Skills are counted by the Skills badge below, not here.
                or_(Instruction.kind.is_(None), Instruction.kind != "skill"),
            ))
        )).scalars().all())
        skills_ids = set((await db.execute(
            select(Instruction.id).where(and_(*base, Instruction.kind == 'skill'))
        )).scalars().all())
        agent_sets: dict = {}
        for ds_id, iid in (await db.execute(
            select(assoc.c.data_source_id, Instruction.id)
            .select_from(Instruction)
            .join(assoc, assoc.c.instruction_id == Instruction.id)
            .where(and_(*base))
        )).all():
            agent_sets.setdefault(str(ds_id), set()).add(str(iid))

        # Fold not-in-main pending instructions into the same surfaces so the
        # badges match the rows the lazy list now returns (which include pending).
        # Badge state uses the same authoritative live-hunk test as the detail
        # pane. ``verify=False`` retains the cheap equality fast paths, but any
        # drifted remainder is diffed before it can be advertised as pending.
        pending_ids = {str(i) for i in await self.get_pending_change_instruction_ids(
            db, organization, current_user, verify=False)}
        pending_ids = await self._visible_pending_instruction_ids(db, organization, current_user, pending_ids)
        pending_by_agent: dict = {}
        if pending_ids:
            pid_list = list(pending_ids)
            for iid, kind, scope in (await db.execute(
                select(Instruction.id, Instruction.kind, Instruction.scope_mode).where(Instruction.id.in_(pid_list))
            )).all():
                if kind == 'skill':
                    skills_ids.add(str(iid))
                elif scope == 'global':
                    global_ids.add(str(iid))
            for ds_id, iid in (await db.execute(
                select(assoc.c.data_source_id, assoc.c.instruction_id)
                .where(assoc.c.instruction_id.in_(pid_list))
            )).all():
                agent_sets.setdefault(str(ds_id), set()).add(str(iid))
                pending_by_agent[str(ds_id)] = True
                global_ids.discard(str(iid))

        # Apply the SAME per-user table-accessibility cut the list applies
        # (_filter_list_items_by_table_accessibility), so a table-pinned
        # instruction the user can't see in the lazy list is not counted in the
        # tree badge. Without this, the Instructions node shows the badge count
        # (e.g. 3) then drops to the list length (0) once the rows load → the
        # reported 3→0 flicker / "No instructions yet".
        if current_user is not None:
            all_counted = global_ids | skills_ids
            for v in agent_sets.values():
                all_counted |= v
            hidden = await self._table_inaccessible_instruction_ids(
                db, list(all_counted), str(current_user.id)
            )
            if hidden:
                global_ids -= hidden
                skills_ids -= hidden
                for ds_id in list(agent_sets.keys()):
                    agent_sets[ds_id] -= hidden
                    if not agent_sets[ds_id]:
                        del agent_sets[ds_id]
                        pending_by_agent.pop(ds_id, None)
                pending_ids -= hidden

        by_agent = {k: len(v) for k, v in agent_sets.items()}

        # Instructions the org holds that the live build is NOT carrying. Every
        # other count here is scoped to the main build, so without this the
        # badges report a number that silently shrinks when instructions stop
        # reaching the agent — the tree would agree with itself while disagreeing
        # with reality.
        not_live = 0
        not_live_id_set: set = set()
        try:
            from app.models.build_content import BuildContent
            main_build_id = await resolve_main_build_id(db, str(organization.id))
            if main_build_id:
                visible = await self._visible_main_build_conditions(db, organization, current_user)
                # Drop the build-membership clause and invert it.
                without_membership = [
                    c for c in visible
                    if "build_contents" not in str(c).lower()
                ]
                not_live_ids = set((await db.execute(
                    select(Instruction.id).where(and_(
                        *without_membership,
                        ~Instruction.id.in_(
                            select(BuildContent.instruction_id)
                            .where(BuildContent.build_id == main_build_id)
                        ),
                    ))
                )).scalars().all())
                if current_user is not None and not_live_ids:
                    hidden_nl = await self._table_inaccessible_instruction_ids(
                        db, [str(i) for i in not_live_ids], str(current_user.id)
                    )
                    not_live_ids -= {i for i in not_live_ids if str(i) in hidden_nl}
                not_live_id_set = {str(i) for i in not_live_ids}
                not_live = len(not_live_id_set)
        except Exception as e:  # never let a badge break the tree
            logger.warning(f"Failed to count not-live instructions: {e}")

        # UNION, not a sum. A pending instruction the live build isn't carrying
        # (someone proposed it and it was never published) appears in BOTH sets:
        # it is folded into the live surfaces above as pending, and it is
        # not-live by definition. Adding the two counted it twice, so the
        # "All instructions" badge reported more instructions than the org has —
        # 220 against 139 real ones in the deployment that reported this.
        # Taken from the base conditions, not from the groups above: rules given
        # through a folder, and unassigned ones, sit in none of those groups.
        live_ids = {str(i) for i in (await db.execute(
            select(Instruction.id).where(and_(*base))
        )).scalars().all()}
        if current_user is not None and live_ids:
            live_ids -= {str(i) for i in await self._table_inaccessible_instruction_ids(
                db, list(live_ids), str(current_user.id)
            )}
        total = len(live_ids | pending_ids | not_live_id_set)

        return {
            "global": len(global_ids),
            "skills": len(skills_ids),
            "not_live": not_live,
            "total": total,
            "pending_total": len(pending_ids),
            "by_agent": by_agent,
            "pending_by_agent": pending_by_agent,
            # The full per-instruction pending set, already computed above. Returned
            # so the client can drive the per-row "pending review" dots from this
            # single call instead of a second org-wide /pending-changes sweep.
            "pending_instruction_ids": sorted(pending_ids),
        }

    async def search_knowledge(
        self, db, organization, current_user, q: str, limit: int = 20,
        data_source_id: Optional[str] = None, show_all: bool = False,
    ) -> dict:
        """Cross-entity search for the /agents 'Search everything' box. Returns a
        grouped shape (distinct from the instruction list): matching agents
        (data sources) AND matching instructions, each visibility-scoped.

        With `data_source_id` the search is scoped to that agent: only
        instructions attached to it (as its tree group lists them — global ones
        live in their own group), and no agents."""
        from app.services.data_source_service import DataSourceService

        q = (q or "").strip()
        if not q:
            return {"agents": [], "instructions": []}

        # Instructions: reuse the list path (server-side search + visibility).
        inst_resp = await self.get_instructions(
            db=db, organization=organization, current_user=current_user,
            skip=0, limit=limit, search=q,
            include_own=True, include_drafts=True, include_archived=True,
            data_source_ids=[data_source_id] if data_source_id else None,
            include_global=False,
        )
        instructions = inst_resp.get("items", [])
        if data_source_id:
            return {"agents": [], "instructions": instructions}

        # Agents: filter the caller's visible data sources by name (small list).
        # show_all mirrors the /agents tree's "Show all agents" toggle so that an
        # admin who sees an agent there only via show-all (not an explicit
        # membership) can still find it here. get_active_data_sources gates
        # show_all behind can_view_all_data_sources, so a non-admin can't widen
        # the result by passing the flag.
        ql = q.lower()
        agents_all = await DataSourceService().get_active_data_sources(
            db, organization, current_user, include_unconnected=True, show_all=show_all
        )
        matched = [a for a in agents_all if ql in (getattr(a, "name", "") or "").lower()]
        # Sort by name BEFORE applying the limit, so the capped set is the
        # alphabetically-first matches and the "Agents" results group reads in
        # the same A–Z order as the /agents tree (case-insensitive to match the
        # tree's locale-aware client sort).
        matched.sort(key=lambda a: (getattr(a, "name", "") or "").lower())
        agents = matched[:limit]

        return {"agents": agents, "instructions": instructions}

    async def get_available_source_types(
        self,
        db: AsyncSession,
        organization: Organization
    ) -> List[Dict[str, Any]]:
        """Get available source types based on existing instructions.
        
        Returns a list of source type objects with value, label, and icon info.
        - User: only shown if user instructions exist
        - AI: always shown
        - Git: always shown (covers all git-sourced instructions)
        - Plus dynamic sub-types (dbt, markdown, etc.) if they exist
        """
        from sqlalchemy import distinct
        
        available_types = []
        
        # Check for user instructions (only show if exists)
        user_count = await db.scalar(
            select(func.count(distinct(Instruction.id)))
            .where(
                and_(
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None,
                    Instruction.source_type == 'user'
                )
            )
        )
        if user_count and user_count > 0:
            available_types.append({
                'value': 'user',
                'label': 'User',
                'heroicon': 'i-heroicons-user'
            })
        
        # AI is always shown
        available_types.append({
            'value': 'ai',
            'label': 'AI',
            'heroicon': 'i-heroicons-sparkles'
        })
        
        # Git is always shown (covers all git-sourced instructions)
        available_types.append({
            'value': 'git',
            'label': 'Git',
            'icon': '/icons/git-branch.svg'
        })
        
        # Check for dbt instructions (git + dbt_* resource types)
        # Support both: new flow (structured_data->>'resource_type') and legacy (MetadataResource join)
        dbt_count = await db.scalar(
            select(func.count(distinct(Instruction.id)))
            .select_from(Instruction)
            .outerjoin(MetadataResource, Instruction.source_metadata_resource_id == MetadataResource.id)
            .where(
                and_(
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None,
                    Instruction.source_type == 'git',
                    or_(
                        Instruction.structured_data['resource_type'].as_string().like('dbt_%'),
                        MetadataResource.resource_type.like('dbt_%'),
                    )
                )
            )
        )
        if dbt_count and dbt_count > 0:
            available_types.append({
                'value': 'dbt',
                'label': 'dbt',
                'icon': '/icons/dbt.png'
            })

        # Check for markdown instructions
        markdown_count = await db.scalar(
            select(func.count(distinct(Instruction.id)))
            .select_from(Instruction)
            .outerjoin(MetadataResource, Instruction.source_metadata_resource_id == MetadataResource.id)
            .where(
                and_(
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None,
                    Instruction.source_type == 'git',
                    or_(
                        Instruction.structured_data['resource_type'].as_string() == 'markdown_document',
                        MetadataResource.resource_type == 'markdown_document',
                    )
                )
            )
        )
        if markdown_count and markdown_count > 0:
            available_types.append({
                'value': 'markdown',
                'label': 'Markdown',
                'icon': '/icons/markdown.png'
            })
        
        return available_types

    async def get_instruction(
        self, 
        db: AsyncSession, 
        instruction_id: str, 
        organization: Organization,
        current_user: User
    ) -> Optional[InstructionSchema]:
        """Get a single instruction by ID"""

        # Singular response uses InstructionSchema → DataSourceSchema, which
        # includes memberships, git_repository, and connections. Suppress the
        # rest of the DS lazy="selectin" cascade (reports/widgets/queries/...)
        # which the response never exposes.
        query = (
            select(Instruction)
            .options(
                selectinload(Instruction.user),
                selectinload(Instruction.data_sources).options(
                    lazyload("*"),
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.git_repository),
                    selectinload(DataSource.connections).options(lazyload("*")),
                    selectinload(DataSource.primary_instruction),
                ),
                selectinload(Instruction.reviewed_by),
                selectinload(Instruction.references),
                selectinload(Instruction.labels),
            )
            .where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        
        result = await db.execute(query)
        instruction = result.scalar_one_or_none()
        
        if not instruction:
            return None

        return await self._instruction_to_schema_with_references(
            db, instruction, organization=organization, current_user=current_user
        )

    async def get_instruction_access_view(
        self,
        db: AsyncSession,
        instruction_id: str,
        organization: Organization,
    ) -> Optional[Instruction]:
        """Instruction row + attached data-source ids only — just enough for
        ``user_can_view_instruction``. Read endpoints that don't return the
        detail schema (e.g. review-hunks) use this instead of
        ``get_instruction``, whose eager graph (memberships, git repo, every
        agent's connections, references, labels) is wasted on an access check.
        """
        result = await db.execute(
            select(Instruction)
            .options(
                lazyload("*"),
                selectinload(Instruction.data_sources).options(lazyload("*")),
            )
            .where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        return result.scalar_one_or_none()

    async def user_can_view_instruction(
        self,
        db: AsyncSession,
        instruction,
        current_user: User,
        organization: Organization,
    ) -> bool:
        """Mirror the list's per-data-source visibility for a single instruction.

        Viewable iff the instruction is global (attached to no data source), or
        attached to a data source that is public, that the user is an explicit
        member of, or that the user holds ``manage_instructions`` on. Used to
        gate read/detail endpoints (the instruction modal, version history,
        pending builds) so an instruction for an agent the user never joined
        isn't reachable by id even though it's hidden from the list.

        Visibility is a UNION over the attached agents (authority over any one
        of them lets you see the row); mutating it still requires authority over
        EVERY one — see ``_require_instruction_authority`` in the route layer.

        The manage tier matters because otherwise write and read disagree: an
        org-level ``manage_instructions`` holder passes the write gate (which
        resolves through ORG_PERM_IMPLIES_RESOURCE) but joins no agents, so they
        could create an instruction and then get a 404 reading back the very row
        they just wrote. Discovery stays membership-scoped — the agent tree still
        won't list agents they never joined — but a row they may manage must be
        reachable by id.

        That tier is deliberately narrow. ``has_resource_permission`` answers
        True for EVERY resource when the caller holds ``full_admin_access``, so
        asking it directly would hand every full admin by-id read access to every
        private agent's instructions — which is exactly what membership-scoped
        discovery exists to prevent. Authority therefore counts only as an
        explicit grant ON one of the attached agents, plus authorship for the
        write/read symmetry the tier was added for: you can always read back a
        row you wrote, and someone else's row on an agent you never joined stays
        a 404 no matter how senior you are.
        """
        ds_list = getattr(instruction, "data_sources", None) or []
        ds_ids = {str(getattr(d, "id", None)) for d in ds_list if getattr(d, "id", None)}
        from app.services.folder_knowledge import instruction_folder_ids
        from app.core.permission_resolver import resolve_permissions
        folders = await instruction_folder_ids(db, instruction.id)
        if folders:
            rights = await resolve_permissions(db, current_user.id, organization.id)
            for fid in folders:
                if rights.has_resource_permission("folder", fid, "manage_instructions"):
                    return True
                if rights.has_resource_permission("folder", fid, "view"):
                    from app.services.folder_knowledge import readable_folder_rules
                    if await readable_folder_rules(db, organization, current_user, fid, [instruction.id]):
                        return True
        if not ds_ids:
            mode = await db.scalar(select(Instruction.scope_mode).where(Instruction.id == instruction.id))
            if mode == "targeted" and not folders:
                # Unassigned: applies to nobody; org instruction managers clean it up.
                return await can_see_unassigned(db, current_user, organization)
            return mode == "global"

        from app.core.permission_resolver import (
            get_member_data_source_ids, resolve_permissions,
        )
        member_ids = {
            str(m)
            for m in await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
        }
        if ds_ids & member_ids:
            return True

        if str(getattr(instruction, "user_id", "") or "") == str(current_user.id):
            return True

        resolved = await resolve_permissions(
            db, str(current_user.id), str(organization.id)
        )
        # Explicit per-agent grants only: iterate the grant table rather than
        # probing has_resource_permission per attached agent, so the
        # full_admin_access wildcard cannot answer for an agent nobody granted.
        granted_ids = {
            rid
            for (rtype, rid) in resolved.resource_permissions
            if rtype == "data_source"
            and resolved.has_resource_permission(
                "data_source", rid, "manage_instructions"
            )
        }
        if ds_ids & granted_ids:
            return True

        result = await db.execute(
            select(DataSource.id).where(
                and_(
                    DataSource.id.in_(ds_ids),
                    DataSource.organization_id == organization.id,
                    DataSource.is_public == True,
                )
            )
        )
        public_ids = {str(r[0]) for r in result.all()}
        return bool(ds_ids & public_ids)

    @staticmethod
    def _link_tables():
        from app.models.folder import folder_instructions
        from app.models.instruction import instruction_data_source_association
        from app.models.instruction_label import instruction_label_association
        from app.models.instruction_reference import InstructionReference
        return (instruction_data_source_association, instruction_label_association, folder_instructions,
                InstructionReference.__table__)

    @staticmethod
    async def _rows_of(db: AsyncSession, table, column, instruction_id: str) -> List[dict]:
        rows = [dict(r) for r in (await db.execute(select(table).where(column == instruction_id))).mappings()]
        return sorted(rows, key=lambda row: [str(v) for v in row.values()])

    async def _saved_state(self, db: AsyncSession, instruction_id: str) -> dict:
        """The instruction's row and its links, as this transaction sees them."""
        row = Instruction.__table__
        return {"row": (await self._rows_of(db, row, row.c.id, instruction_id))[0],
                **{t.name: await self._rows_of(db, t, t.c.instruction_id, instruction_id) for t in self._link_tables()}}

    async def _put_back(self, db: AsyncSession, instruction_id: str, before: dict, edited: dict, version_id: str) -> None:
        """Undo a committed edit that could not be published: ``edited`` back
        to ``before``, unless someone has saved the instruction since."""
        from sqlalchemy import null
        row = Instruction.__table__
        previous = before["row"]["current_version_id"]
        changed = {k: null() if v is None else v for k, v in before["row"].items() if edited["row"][k] != v}
        # Another build promoted meanwhile points the row at the live version again.
        ours = or_(row.c.current_version_id == version_id,
                   row.c.current_version_id.is_(None) if previous is None else row.c.current_version_id == previous)
        put_back = await db.execute(sql_update(row).where(row.c.id == instruction_id, ours).values(
            **{**changed, "current_version_id": previous}))
        if not put_back.rowcount:
            return
        for table in self._link_tables():
            old, new = before[table.name], edited[table.name]
            if old == new or await self._rows_of(db, table, table.c.instruction_id, instruction_id) != new:
                continue
            await db.execute(table.delete().where(table.c.instruction_id == instruction_id))
            if old:
                await db.execute(table.insert(), old)

    async def update_instruction(
        self,
        db: AsyncSession,
        instruction_id: str,
        instruction_data: InstructionUpdate,
        organization: Organization,
        current_user: User,
        target_folder_ids: Optional[List[str]] = None,
    ) -> Optional[InstructionSchema]:
        """Update an instruction with proper permission and workflow handling"""
        
        # Get the instruction
        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        # Determine membership/permissions; non-members cannot update regardless of ownership
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        if not user_permissions:
            raise HTTPException(status_code=403, detail="Permission denied: not an organization member")
        
        # Determine what type of update this is and check permissions
        update_type = await self._determine_update_type(
            db, instruction, instruction_data, current_user, organization, user_permissions
        )

        # Edits of one instruction take turns: this write holds its row until the
        # new text, its version and the pointer to it are committed together, so
        # the version read next cannot move between this check and the commit.
        await db.execute(
            sql_update(Instruction).where(Instruction.id == instruction_id)
            .values(updated_at=Instruction.updated_at).execution_options(synchronize_session=False)
        )
        previous_version_id = await db.scalar(
            select(Instruction.current_version_id).where(Instruction.id == instruction_id))
        if instruction_data.base_version_id and instruction_data.base_version_id != previous_version_id:
            # Someone saved it after this editor opened it: writing now would
            # quietly put the older text back over theirs.
            raise AppError.conflict(
                ErrorCode.INSTRUCTION_CHANGED,
                "This instruction was changed by someone else since you opened it.",
            )
        before = await self._saved_state(db, instruction_id)

        # Handle the update based on type
        if update_type == "admin_edit":
            await self._handle_admin_edit(instruction, instruction_data, current_user)
        elif update_type == "agent_edit":
            await self._handle_agent_edit(instruction, instruction_data, current_user)
        elif update_type == "owner_edit":
            await self._handle_owner_edit(instruction, instruction_data)
        elif update_type == "suggester_edit":
            # Suggester edits use the same safe field subset as owner edits (no status changes).
            # The downstream build-auto-finalize logic will route the resulting build to
            # pending_approval since the user is not an admin.
            await self._handle_owner_edit(instruction, instruction_data)
        else:
            raise HTTPException(status_code=403, detail="Permission denied")

        # Skills always use 'intelligent' (smart) retrieval. Enforce after the
        # edit handlers run so a kind→skill change (or a skill whose load_mode
        # was passed as 'always'/'disabled') is normalized before versioning.
        self._enforce_skill_load_mode(instruction)

        if target_folder_ids is not None:
            from app.models.folder import folder_instructions
            from app.services.folder_knowledge import instruction_folder_ids
            existing = set(await instruction_folder_ids(db, instruction_id))
            requested = set(target_folder_ids)
            removed = existing - requested
            if removed:
                await db.execute(folder_instructions.delete().where(
                    folder_instructions.c.instruction_id == instruction_id,
                    folder_instructions.c.folder_id.in_(removed),
                ))
            if requested - existing:
                await db.execute(folder_instructions.insert(), [
                    {"instruction_id": instruction_id, "folder_id": fid} for fid in requested - existing
                ])
            instruction.scope_mode = "targeted" if requested or instruction.data_sources else "global"

        # Validate everything before the first write: the association helpers
        # below commit, so a save rejected after them would be half applied.
        if instruction_data.data_source_ids:
            await self._validate_data_sources(db, instruction_data.data_source_ids, organization)
        if getattr(instruction_data, "label_ids", None):
            await self._validate_labels(db, instruction_data.label_ids, organization)

        # Handle references if provided
        if getattr(instruction_data, "references", None) is not None:
            # Get current data source IDs for the instruction if not provided in update
            ds_ids = instruction_data.data_source_ids
            if ds_ids is None:
                # Get current data source associations
                current_ds_ids = [ds.id for ds in instruction.data_sources] if instruction.data_sources else None
            else:
                current_ds_ids = ds_ids if ds_ids else None
            await self.reference_service.replace_for_instruction(
                db, instruction.id, instruction_data.references or [], organization, current_ds_ids,
                carry_into_scope=ds_ids is not None,
            )

        # Handle data source associations
        if instruction_data.data_source_ids is not None:
            await self._update_data_source_associations(db, instruction, instruction_data.data_source_ids)

        # Handle label associations
        if getattr(instruction_data, "label_ids", None) is not None:
            await self._update_label_associations(db, instruction, instruction_data.label_ids)

        await db.flush()

        # === Build System Integration ===
        # Create new version if content has changed
        live, failure, version_id, build_id = True, None, None, None
        edited = await self._saved_state(db, instruction_id)
        try:
            # Re-fetch instruction with relationships for version creation
            fresh_for_version = await db.execute(
                select(Instruction)
                .options(
                    selectinload(Instruction.data_sources),
                    selectinload(Instruction.labels),
                    selectinload(Instruction.references),
                )
                .where(Instruction.id == instruction_id)
                # The row may have been read before this edit's turn came.
                .execution_options(populate_existing=True)
            )
            instruction_with_rels = fresh_for_version.scalar_one()
            
            # Check if content has changed
            if await self.version_service.has_content_changed(db, instruction_with_rels):
                # Create new version
                version = await self.version_service.create_version(
                    db, instruction_with_rels, user_id=current_user.id, commit=False
                )

                # Update instruction's current version
                instruction_with_rels.current_version_id = version.id
                await db.commit()
                version_id = str(version.id)

                # Check if we're targeting an existing build (editing within BuildExplorerModal)
                target_build_id = getattr(instruction_data, 'target_build_id', None)
                
                if target_build_id:
                    # Use the specified target build - don't create new one or auto-finalize
                    target_build = await self.build_service.get_build(db, target_build_id)
                    if target_build and target_build.can_be_edited:
                        await self.build_service.add_to_build(
                            db, target_build.id, instruction_with_rels.id, version.id
                        )
                        await db.commit()
                        logger.debug(f"Created version {version.id} for instruction {instruction.id}, added to existing build {target_build.id}")
                    else:
                        logger.warning(f"Target build {target_build_id} not found or not editable, skipping build update")
                else:
                    # Default behavior: Get or create a draft build for user changes
                    build = await self.build_service.get_or_create_draft_build(
                        db, organization.id, source='user', user_id=current_user.id
                    )
                    
                    # Add the version to the build
                    await self.build_service.add_to_build(
                        db, build.id, instruction_with_rels.id, version.id
                    )
                    
                    await db.commit()
                    
                    # Always auto-finalize to keep main build in sync
                    # All instructions (including draft/suggested) are in main for UI display
                    build_id = str(build.id)
                    live = await self._auto_finalize_build(db, build, current_user, user_permissions)
                    if not live:
                        # It lost to another save at the same moment: once more,
                        # from the step it reached. The rollback expired what
                        # this session holds.
                        await db.refresh(current_user)
                        await db.refresh(organization)
                        live = await self._auto_finalize_build(
                            db, await self.build_service.get_build(db, build_id), current_user, user_permissions,
                            resume=True)

                    logger.debug(f"Created version {version_id} for instruction {instruction_id}, added to build {build_id}")
            else:
                await db.commit()
        except Exception as e:
            if not isinstance(e, HTTPException):
                logger.warning("Failed to create version for updated instruction %s: %s", instruction_id, describe_for_log(e))
            # Leave the session usable: a failed statement aborts the transaction.
            await db.rollback()
            live, failure = False, e
        if not live and build_id and await db.scalar(
                select(InstructionBuild.is_main).where(InstructionBuild.id == build_id)):
            # Only what follows the publication failed: the edit is live.
            await db.refresh(current_user)
            await db.refresh(organization)
            live = True
        if not live:
            # The agents still get the previous text. Put the instruction back
            # as it was and drop the unpublished version, so that what readers
            # see is what is live, and saving the same text again is a change,
            # not a conflict, and publishes it.
            if version_id:
                gone = {"deleted_at": datetime.utcnow()}
                await db.execute(sql_update(InstructionVersion).where(InstructionVersion.id == version_id).values(**gone))
                await self._put_back(db, instruction_id, before, edited, version_id)
                if build_id:
                    await db.execute(sql_update(InstructionBuild).where(
                        InstructionBuild.id == build_id, InstructionBuild.is_main.is_(False)).values(**gone))
                await db.commit()
            if isinstance(failure, HTTPException):
                raise failure
            raise AppError(
                ErrorCode.INSTRUCTION_STORE_BUSY,
                "Could not publish the change because the instruction store is busy with another update. "
                "Please save again.",
                status_code=503,
            )

        # Re-fetch instruction with proper eager loading to avoid lazy loading issues
        fresh_instruction = await db.execute(
            select(Instruction)
            .options(
                selectinload(Instruction.user),
                selectinload(Instruction.data_sources).options(
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.primary_instruction),
                ),
                selectinload(Instruction.reviewed_by),
                selectinload(Instruction.references),
                selectinload(Instruction.labels),
            )
            .where(Instruction.id == instruction_id)
        )
        instruction = fresh_instruction.scalar_one()

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="instruction.updated",
                user_id=str(current_user.id),
                resource_type="instruction",
                resource_id=str(instruction.id),
                details={"title": instruction.title, "category": instruction.category},
            )
        except Exception:
            pass

        return await self._instruction_to_schema_with_references(
            db, instruction, organization=organization, current_user=current_user,
        )

    async def revert_instruction_to_version(
        self,
        db: AsyncSession,
        instruction_id: str,
        version_id: str,
        organization: Organization,
        current_user: User,
    ) -> Optional[InstructionSchema]:
        """Revert an instruction to a prior version by creating a NEW version
        that copies the target version's content and adding it to a draft build.

        Admin-only. The version's status field is copied as-is — what is
        actually live is gated by the build promotion (see BuildService.promote_build),
        not the version's status field.
        """
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        if not self._is_admin_permissions(user_permissions):
            raise HTTPException(status_code=403, detail="Permission denied: admin only")

        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None

        target_version = await self.version_service.get_version(db, version_id)
        if not target_version or target_version.instruction_id != instruction.id:
            raise HTTPException(status_code=404, detail="Version not found for this instruction")

        from app.services.folder_knowledge import require_capability
        from app.services.instruction_authority import require_scope_authority, require_instruction_authority
        await require_instruction_authority(db, current_user, organization, instruction)
        for fid in target_version.folder_ids or []:
            await require_capability(db, organization, current_user, fid, "manage_instructions")
        target_mode = target_version.scope_mode or ("targeted" if target_version.data_source_ids else "global")
        if target_version.data_source_ids or target_mode == "global":
            await require_scope_authority(db, current_user, organization, target_version.data_source_ids or [])
        # Create a new version copying everything from the target version.
        # Audit trail is preserved: the new version has its own version_number,
        # created_by_user_id, and created_at — readers can see "v7 created by X
        # at time T with same content as v3".
        new_version = await self.version_service.create_version_from_data(
            db,
            instruction_id=instruction.id,
            text=target_version.text,
            title=target_version.title,
            description=target_version.description,
            structured_data=target_version.structured_data,
            formatted_content=target_version.formatted_content,
            status=target_version.status or 'published',
            kind=target_version.kind,
            load_mode=target_version.load_mode or 'always',
            references_json=target_version.references_json,
            data_source_ids=target_version.data_source_ids,
            scope_mode=target_mode, folder_ids=target_version.folder_ids or [],
            applicable_modes=target_version.applicable_modes, applicable_channels=target_version.applicable_channels,
            label_ids=target_version.label_ids,
            category_ids=target_version.category_ids,
            user_id=current_user.id,
        )

        # Sync the live row so non-version-aware readers see the new content
        # immediately on promotion. (current_version_id is updated by the build
        # promote step; field sync also happens there. Setting here is safe
        # because the build will overwrite with the same values.)
        # Stage in a draft build and auto-finalize. Admins auto-promote to main;
        # if anything is unusual the build sits in pending_approval and the
        # banner in ReportAgentPanel will surface it.
        build = await self.build_service.get_or_create_draft_build(
            db, organization.id, source='user', user_id=current_user.id
        )
        await self.build_service.add_to_build(
            db, build.id, instruction.id, new_version.id
        )
        await db.commit()
        await self._auto_finalize_build(db, build, current_user, user_permissions)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="instruction.reverted",
                user_id=str(current_user.id),
                resource_type="instruction",
                resource_id=str(instruction.id),
                details={
                    "from_version_id": str(target_version.id),
                    "from_version_number": target_version.version_number,
                    "new_version_id": str(new_version.id),
                    "new_version_number": new_version.version_number,
                },
            )
        except Exception:
            pass

        # Return the refreshed instruction
        return await self.get_instruction(db, instruction.id, organization, current_user)

    async def accept_staged_instruction(
        self,
        db: AsyncSession,
        instruction_id: str,
        *,
        build_id: str,
        organization: Organization,
        current_user: User,
    ) -> Optional[InstructionSchema]:
        """Accept ONE brand-new instruction staged in a shared draft build.

        Training sessions add every ``create_instruction`` to a single shared
        draft build. The per-hunk cherry-pick path (``resolve_suggestion`` /
        ``accept_all_hunks``) only works for *edits* — it diffs the suggestion
        against the instruction's live (main) text, and a freshly created
        instruction is not in main yet, so it yields no promotable hunk. Callers
        must therefore promote the staged version directly.

        This promotes the instruction's staged version as an isolated
        build-of-one (copied from current main + just this instruction), then
        detaches ONLY this instruction from the shared draft. The shared draft
        stays in ``draft`` status with its remaining instructions untouched, so
        siblings can still be accepted or rejected independently — unlike
        ``publish_build(instruction_ids=[id])``, which prunes the siblings and
        promotes the whole shared build to main (breaking every later accept).
        """
        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None

        src_build = await self.build_service.get_build(db, build_id)
        if not src_build or str(src_build.organization_id) != str(organization.id) or src_build.is_main:
            return None

        # Find the version staged for this instruction in the shared draft.
        contents = await self.build_service.get_build_contents(db, build_id)
        staged_version_id = next(
            (str(c.instruction_version_id) for c in contents
             if str(c.instruction_id) == str(instruction_id) and c.instruction_version_id),
            None,
        )
        if not staged_version_id:
            # Already resolved (not in the draft anymore) — nothing to accept.
            return await self.get_instruction(db, instruction.id, organization, current_user)

        # The shared draft's pin is only trustworthy if it is one of THIS
        # instruction's versions. A pin to another instruction's version would
        # promote foreign text as this instruction's live content. Check it
        # before anything is written so a refusal leaves no orphan build.
        from app.models.instruction_version import InstructionVersion as _IV
        staged = await db.get(_IV, staged_version_id)
        if staged is None or str(staged.instruction_id) != str(instruction.id):
            return None

        user_permissions = await self._get_user_permissions(db, current_user, organization)

        # 1) Promote the staged version as an isolated build-of-one so ONLY this
        #    instruction goes live; everything else inherits main unchanged.
        nb = await self.build_service.create_build(
            db, organization.id, source="user", user_id=current_user.id, copy_from_main=True,
        )
        await self.build_service.add_to_build(db, nb.id, instruction.id, staged_version_id)
        await db.commit()
        await self._auto_finalize_build(db, nb, current_user, user_permissions)

        # 2) Detach this instruction from the shared draft. The draft is still a
        #    draft (never promoted here), so its other instructions remain
        #    editable and independently resolvable.
        try:
            await self.build_service.remove_from_build(db, build_id, instruction.id)
        except Exception:
            pass

        return await self.get_instruction(db, instruction.id, organization, current_user)

    async def resolve_suggestion(
        self,
        db: AsyncSession,
        instruction_id: str,
        *,
        build_id: Optional[str],
        promote_text: str,
        remaining_text: str,
        title: Optional[str],
        organization: Organization,
        current_user: User,
    ) -> Optional[InstructionSchema]:
        """Apply a per-hunk resolution of a suggested change.

        ``promote_text`` (current + accepted hunks) is promoted as a fresh
        build-of-one when it differs from the live text. ``remaining_text``
        (current + still-pending hunks) is what stays proposed on the source
        suggestion build; when it equals the live text the instruction is
        dropped from that build (the suggestion is fully resolved).
        """
        user_permissions = await self._get_user_permissions(db, current_user, organization)

        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None

        # Resolve the live (current) text and the metadata to carry forward.
        meta_src = None
        if instruction.current_version_id:
            meta_src = await self.version_service.get_version(db, instruction.current_version_id)
        cur_text = (meta_src.text if meta_src else None)
        if cur_text is None:
            cur_text = getattr(instruction, 'text', '') or ''

        async def _mk_version(text: str):
            return await self.version_service.create_version_from_data(
                db,
                instruction_id=instruction.id,
                text=text,
                title=title if title is not None else (meta_src.title if meta_src else getattr(instruction, 'title', None)),
                description=(meta_src.description if meta_src else getattr(instruction, 'description', None)),
                structured_data=(meta_src.structured_data if meta_src else None),
                formatted_content=None,
                status=(meta_src.status if meta_src else 'published') or 'published',
                load_mode=(meta_src.load_mode if meta_src else getattr(instruction, 'load_mode', 'always')) or 'always',
                references_json=(meta_src.references_json if meta_src else None),
                data_source_ids=(meta_src.data_source_ids if meta_src else None),
                label_ids=(meta_src.label_ids if meta_src else None),
                category_ids=(meta_src.category_ids if meta_src else None),
                user_id=current_user.id,
            )

        # 1) Promote the accepted hunks as an isolated build-of-one. We use a
        #    fresh build (not the shared user draft) so only THIS instruction's
        #    change is promoted; everything else inherits main unchanged.
        if (promote_text or '').strip() != (cur_text or '').strip():
            new_version = await _mk_version(promote_text)
            build = await self.build_service.create_build(
                db, organization.id, source='user', user_id=current_user.id, copy_from_main=True
            )
            await self.build_service.add_to_build(db, build.id, instruction.id, new_version.id)
            await db.commit()
            await self._auto_finalize_build(db, build, current_user, user_permissions)
            cur_text = promote_text

        # 2) Reconcile the source suggestion build against what's left pending.
        if build_id:
            src_build = await self.build_service.get_build(db, build_id)
            if src_build and str(src_build.organization_id) == str(organization.id) and not src_build.is_main:
                if (remaining_text or '').strip() == (cur_text or '').strip():
                    # Nothing left to propose — drop this instruction from the
                    # suggestion. Other instructions in the build are untouched.
                    try:
                        await self.build_service.remove_from_build(db, build_id, instruction.id)
                    except Exception:
                        pass
                    # The suggestion is fully handled — clear it from the Review feed.
                    try:
                        from app.services.review_service import review_service
                        await review_service.resolve_for_instruction(
                            db, organization_id=str(organization.id), instruction_id=str(instruction.id),
                            how="suggestion_reviewed", by_user_id=str(current_user.id) if current_user else None,
                        )
                    except Exception:
                        pass
                else:
                    # Persist the shrunken proposal so the remaining hunks keep
                    # showing (diffed against the new current text).
                    rem_version = await _mk_version(remaining_text)
                    await self.build_service.add_to_build(db, build_id, instruction.id, rem_version.id)
                    await db.commit()

        return await self.get_instruction(db, instruction.id, organization, current_user)

    # ── Per-hunk tracked changes (immutable cherry-pick model) ────────────────
    async def _pending_suggestion_builds(self, db: AsyncSession, instruction_id: str, organization: Organization):
        """Non-main draft/pending builds (user|ai|git) that contain this
        instruction, newest first. Each is an immutable suggestion snapshot."""
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion as _IV
        rows = (await db.execute(
            select(InstructionBuild, _IV.text, _IV.id)
            .join(BuildContent, BuildContent.build_id == InstructionBuild.id)
            .join(_IV, _IV.id == BuildContent.instruction_version_id)
            .options(selectinload(InstructionBuild.created_by_user))
            .where(
                BuildContent.instruction_id == instruction_id,
                InstructionBuild.organization_id == str(organization.id),
                InstructionBuild.is_main == False,  # noqa: E712
                InstructionBuild.deleted_at == None,  # noqa: E711
                InstructionBuild.status.in_(["draft", "pending_approval"]),
                InstructionBuild.source.in_(["user", "ai", "git"]),
            )
            .order_by(InstructionBuild.created_at.desc())
        )).all()
        return rows

    async def _main_text_of(self, db: AsyncSession, instruction):
        """Current live (main) text + version id of an instruction, read
        AUTHORITATIVELY from the is_main build's content. (Instruction.current_
        version_id is updated by promote via raw SQL and can be stale in a cached
        session; the is_main build query always reflects committed state.)"""
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion as _IV
        row = (await db.execute(
            select(_IV.id, _IV.text)
            .join(BuildContent, BuildContent.instruction_version_id == _IV.id)
            .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
            .where(
                InstructionBuild.is_main == True,  # noqa: E712
                InstructionBuild.organization_id == str(instruction.organization_id),
                InstructionBuild.deleted_at == None,  # noqa: E711
                BuildContent.instruction_id == str(instruction.id),
            ).limit(1)
        )).first()
        if row:
            main_vid = str(row[0])
            meta_src = await self.version_service.get_version(db, main_vid)
            return (row[1] or ""), main_vid, meta_src
        # No main-build content row for this instruction — two distinct cases.
        meta_src = None
        if instruction.current_version_id:
            meta_src = await self.version_service.get_version(db, instruction.current_version_id)
        if await self._org_has_main_build(db, instruction.organization_id):
            # The org HAS a main build and this instruction isn't in it: a NEW
            # instruction that so far exists only in pending suggestion builds.
            # Its live baseline is EMPTY text. The row/current-version cache
            # holds the staged draft itself, so falling back to it would diff
            # the proposal against its own text and collapse the review to zero
            # hunks ("no pending changes" for a change nobody has approved).
            # meta_src still comes from the staged version so accept flows
            # preserve its title/status/references when creating the live one.
            return "", None, meta_src
        # Legacy: the org predates main-build content — the cached row/current
        # version IS the live text.
        main_text = (meta_src.text if meta_src else getattr(instruction, "text", "")) or ""
        main_vid = str(instruction.current_version_id) if instruction.current_version_id else None
        return main_text, main_vid, meta_src

    @staticmethod
    def _rejected_keys(build, instruction_id: str) -> set:
        return {
            r.get("key")
            for r in (getattr(build, "rejected_hunks", None) or [])
            if r.get("instruction_id") == str(instruction_id)
        }

    async def _build_base_text(self, db: AsyncSession, build, instruction_id: str) -> str:
        """Text this build's change to `instruction_id` was written against.

        Prefers BuildContent.base_version_id — recorded per (build, instruction)
        when the build first changed it, so it stays correct however often main
        moves while the suggestion sits in review. Falls back to the build's
        fork point (base_build_id) for rows written before that column existed,
        which is the historical behavior and its historical staleness.
        '' when there is no base at all (a brand-new instruction)."""
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion as _IV

        base_vid = (await db.execute(
            select(BuildContent.base_version_id).where(
                BuildContent.build_id == str(build.id),
                BuildContent.instruction_id == str(instruction_id),
            )
        )).scalar()
        if base_vid:
            txt = (await db.execute(
                select(_IV.text).where(_IV.id == str(base_vid))
            )).scalar()
            return txt or ""

        base_id = getattr(build, "base_build_id", None)
        if not base_id:
            return ""
        txt = await self._build_instruction_text(db, str(base_id), instruction_id)
        return txt or ""

    async def _build_base_version_id(self, db: AsyncSession, build, instruction_id: str) -> Optional[str]:
        """Version id this build's change to `instruction_id` was written
        against — the same baseline `_build_base_text` resolves (stamped
        base_version_id, else the fork point). None for a brand-new
        instruction."""
        from app.models.build_content import BuildContent

        base_vid = (await db.execute(
            select(BuildContent.base_version_id).where(
                BuildContent.build_id == str(build.id),
                BuildContent.instruction_id == str(instruction_id),
            )
        )).scalar()
        if base_vid:
            return str(base_vid)
        base_id = getattr(build, "base_build_id", None)
        if not base_id:
            return None
        vid = (await db.execute(
            select(BuildContent.instruction_version_id).where(
                BuildContent.build_id == str(base_id),
                BuildContent.instruction_id == str(instruction_id),
            )
        )).scalar()
        return str(vid) if vid else None

    async def _version_field_metas(self, db: AsyncSession, version_ids) -> dict:
        """{version_id: reviewable field metadata} for the given versions, in
        one query (see app.services.field_changes)."""
        from app.models.instruction_version import InstructionVersion as _IV
        from app.services.field_changes import field_meta
        ids = sorted({str(v) for v in (version_ids or ()) if v})
        out: dict = {}
        # Chunked: the org-wide pending sweep passes one id per open proposal.
        for i in range(0, len(ids), 500):
            for vid, st, lm in (await db.execute(
                select(_IV.id, _IV.status, _IV.load_mode).where(_IV.id.in_(ids[i:i + 500]))
            )).all():
                out[str(vid)] = field_meta(st, lm)
        return out

    async def _live_field_changes_by_row(self, db: AsyncSession, rows, instruction_id: str, main_vid) -> list:
        """Unresolved field changes per `_pending_suggestion_builds` row, in row
        order — the field counterpart of the per-row rebased hunks the accept
        and reject paths validate a selection against."""
        from app.services.field_changes import field_changes_against_main
        base_vids = [await self._build_base_version_id(db, b, instruction_id) for b, _t, _v in rows]
        metas = await self._version_field_metas(
            db, [v for _b, _t, v in rows] + base_vids + [main_vid],
        )
        main_meta = metas.get(str(main_vid)) if main_vid else None
        return [
            field_changes_against_main(
                metas.get(str(bv)) if bv else None,
                metas.get(str(pv)),
                main_meta,
                self._rejected_keys(build, instruction_id),
            )
            for (build, _t, pv), bv in zip(rows, base_vids)
        ]

    async def review_hunks(self, db: AsyncSession, instruction_id: str, *, organization: Organization, current_user: User):
        """Per-instruction tracked changes. For each pending suggestion, compute
        its INTENT hunks (diff base->proposed), then keep only those that (a)
        aren't rejected, (b) apply cleanly onto current main (no conflict), and
        (c) actually change main (not already applied). Each surfaced hunk is
        rendered against current main so the UI overlays it on live text."""
        from app.services.text_hunks import (
            RebasedHunkCache,
            hunk_is_resolved,
            rebased_hunks_against_main,
        )
        from app.models.agent_execution import AgentExecution
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion as _IV
        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None
        main_text, main_vid, _meta = await self._main_text_of(db, instruction)
        rows = await self._pending_suggestion_builds(db, instruction_id, organization)

        # A build snapshots EVERY instruction, so most pending builds contain
        # this instruction only as an unchanged carry-over of their base. The
        # old path paid one base-text query + a word-level diff per build —
        # O(all pending builds in the org) — which is what made review-hunks
        # take seconds once suggestion builds accumulated. Bulk-load every
        # build's base version/text for this instruction in ONE query, then
        # skip carry-overs (proposed version == base version: no intended
        # change, zero hunks by construction) before any diff work. Same rule
        # as the batched get_pending_change_instruction_ids sweep.
        base_ids = {
            str(b.base_build_id) for b, _t, _v in rows
            if getattr(b, "base_build_id", None)
        }
        base_vid_by_build: dict = {}
        base_text_by_build: dict = {}
        if base_ids:
            for bid, vid, txt in (await db.execute(
                select(BuildContent.build_id, BuildContent.instruction_version_id, _IV.text)
                .join(_IV, _IV.id == BuildContent.instruction_version_id)
                .where(
                    BuildContent.build_id.in_(base_ids),
                    BuildContent.instruction_id == str(instruction_id),
                )
            )).all():
                base_vid_by_build[str(bid)] = str(vid)
                base_text_by_build[str(bid)] = txt or ""

        # Per-suggestion baselines (BuildContent.base_version_id): what each
        # build's change was actually written against. Preferred over the
        # fork-point lookup above, which goes stale the moment main moves —
        # see BuildContent.base_version_id. One bulk query, same shape.
        stamped_vid: dict = {}
        stamped_text: dict = {}
        for bid, bvid, txt in (await db.execute(
            select(BuildContent.build_id, BuildContent.base_version_id, _IV.text)
            .join(_IV, _IV.id == BuildContent.base_version_id)
            .where(
                BuildContent.build_id.in_({str(b.id) for b, _t, _v in rows}),
                BuildContent.instruction_id == str(instruction_id),
            )
        )).all():
            stamped_vid[str(bid)] = str(bvid)
            stamped_text[str(bid)] = txt or ""

        live_rows = []
        base_vid_of_build: dict = {}
        for build, proposed_text, proposed_vid in rows:
            bid = str(build.id)
            base_id = str(build.base_build_id) if getattr(build, "base_build_id", None) else None
            # Carry-over check against whichever baseline we will actually diff
            # from, so a row whose proposal equals its baseline is skipped for
            # the same reason under both paths.
            effective_base_vid = stamped_vid.get(bid) or (
                base_vid_by_build.get(base_id) if base_id else None
            )
            if effective_base_vid == str(proposed_vid):
                continue
            base_vid_of_build[bid] = effective_base_vid
            # Settled suggestions (fully resolved by an accept/reject while main
            # and the proposal were exactly these versions) yield no unrejected
            # hunks by construction — skip the rebase instead of re-proving it.
            if self._settled_marker_matches(build, str(instruction_id), proposed_vid):
                continue
            # Voided by a delete of this instruction — nothing left to review.
            if self._voided_marker_matches(build, str(instruction_id)):
                continue
            if bid in stamped_text:
                base_text = stamped_text[bid]
            else:
                base_text = base_text_by_build.get(base_id, "") if base_id else ""
            live_rows.append((build, proposed_text, proposed_vid, base_text))

        # Evidence for the surviving proposed versions — one bulk query. Brief
        # provenance notes stamped by the AI create/edit_instruction tools;
        # shown next to "AI suggestion" in the per-hunk review.
        evidence_by_vid: dict = {}
        proposed_vids = {str(v) for _b, _t, v, _bt in live_rows}
        if proposed_vids:
            for vid, ev in (await db.execute(
                select(_IV.id, _IV.evidence).where(_IV.id.in_(proposed_vids))
            )).all():
                if ev:
                    evidence_by_vid[str(vid)] = ev

        # Agent-execution traces for the surviving builds — one query, not one
        # per build.
        exec_ids = {
            str(b.agent_execution_id) for b, _t, _v, _bt in live_rows
            if getattr(b, "agent_execution_id", None)
        }
        trace_by_exec: dict = {}
        if exec_ids:
            for eid, rid, cid in (await db.execute(
                select(AgentExecution.id, AgentExecution.report_id, AgentExecution.completion_id)
                .where(AgentExecution.id.in_(exec_ids))
            )).all():
                trace_by_exec[str(eid)] = {
                    "report_id": str(rid) if rid else None,
                    "completion_id": str(cid) if cid else None,
                }

        # The word-level rebase below is CPU-bound Python. Run the WHOLE batch in
        # a worker thread rather than on the event loop: with an instruction
        # carrying dozens of suggestions this is the difference between one slow
        # response and a worker that stalls every other request behind it (the
        # gap a customer measured between a 23.5s API call and a 30.6s page).
        # One hop for the batch, not one per suggestion.
        # Read everything the rebase needs OFF the ORM here, on the event loop.
        # `live_rows` carries SQLAlchemy build objects, and touching those from a
        # worker thread is not safe: an expired or deferred attribute would try
        # to emit SQL on the async session from the wrong thread. The thread gets
        # plain strings and sets only.
        rebase_inputs = [
            (base_text or "", proposed_text or "", self._rejected_keys(build, instruction_id))
            for build, proposed_text, _proposed_vid, base_text in live_rows
        ]

        def _rebase_all():
            # One cache for the whole batch. Every suggestion on an instruction
            # is rebased against the SAME main text, and suggestions forked from
            # the same build share a base — so the (base, main) alignment, which
            # is the quadratic half of the work, is computed once instead of once
            # per suggestion. On an instruction carrying dozens of suggestions
            # that is most of the cost.
            cache = RebasedHunkCache()
            out = []
            for base_text, proposed_text, rejected in rebase_inputs:
                # Lenient: rebase the suggestion's intent onto current main so a
                # STALE suggestion (forked from an older main) still surfaces
                # reviewable hunks instead of collapsing to nothing. Identical to
                # the strict path when main hasn't drifted.
                shown = [
                    h
                    for h in rebased_hunks_against_main(
                        base_text, proposed_text, main_text, cache=cache
                    )
                    if not hunk_is_resolved(h, rejected)
                ]
                # Compatibility aliases are server-internal; the client acts
                # only on the canonical current key.
                for h in shown:
                    h.pop("_legacy_key", None)
                    h.pop("_unscoped_key", None)
                out.append(shown)
            return out

        async with _HUNK_CPU:
            shown_by_row = await asyncio.to_thread(_rebase_all)

        # Field-level changes (status, load_mode) have no text, so they never
        # show up as a hunk. Compare each suggestion's metadata 3-way against
        # its baseline and main; a status-only suggestion is reviewable here
        # rather than reading as "nothing pending". No main version means the
        # instruction is not live yet — a create, reviewed as its text.
        from app.services.field_changes import field_changes_against_main
        metas = await self._version_field_metas(
            db,
            [v for _b, _t, v, _bt in live_rows]
            + list(base_vid_of_build.values())
            + [main_vid],
        )
        main_meta = metas.get(str(main_vid)) if main_vid else None

        suggestions = []
        for (build, proposed_text, proposed_vid, base_text), shown in zip(live_rows, shown_by_row):
            base_vid = base_vid_of_build.get(str(build.id))
            fields = field_changes_against_main(
                metas.get(str(base_vid)) if base_vid else None,
                metas.get(str(proposed_vid)),
                main_meta,
                self._rejected_keys(build, instruction_id),
            )
            if not shown and not fields:
                continue
            trace = None
            if getattr(build, "agent_execution_id", None):
                trace = trace_by_exec.get(str(build.agent_execution_id))
            creator = getattr(build, "created_by_user", None)
            suggestions.append({
                "build_id": str(build.id),
                "build_number": build.build_number,
                "source": build.source,
                "created_at": build.created_at.isoformat() if build.created_at else None,
                "created_by": ({"id": str(creator.id), "name": getattr(creator, "name", None) or getattr(creator, "email", None)} if creator else None),
                "proposed_version_id": str(proposed_vid),
                "message": build.description,
                "evidence": evidence_by_vid.get(str(proposed_vid)),
                "report_id": (trace or {}).get("report_id"),
                "completion_id": (trace or {}).get("completion_id"),
                "hunks": shown,
                "field_changes": fields,
            })
        # Display names of this instruction's references, so the review UI can
        # chip multi-word @mentions ("@Sales Orders") the same way the read-only
        # instruction view does — parsing them needs the set of known names.
        from app.models.instruction_reference import InstructionReference
        reference_names = [
            name for (name,) in (await db.execute(
                select(InstructionReference.display_text)
                .where(InstructionReference.instruction_id == instruction_id)
                .where(InstructionReference.display_text.isnot(None))
            )).all()
            if name
        ]
        return {
            "main_build_id": await resolve_main_build_id(db, str(organization.id)),
            "main_version_id": main_vid,
            "main_text": main_text,
            "suggestions": suggestions,
            "reference_names": reference_names,
        }

    async def get_pending_change_instruction_ids(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        *,
        candidate_ids: Optional[List[str]] = None,
        verify: bool = True,
    ) -> set:
        """Set of instruction IDs that have at least one LIVE review hunk (the
        per-hunk cherry-pick model).

        Two execution tiers, chosen by ``verify``; both are authoritative:

        ``verify=True`` (detail, review, accept/reject) is authoritative. It runs
        the word-level 3-way rebase for suggestions whose base no longer matches
        main, which is what makes a *covered* suggestion — one whose change is
        already applied — correctly read as "Active" rather than pending.

        ``verify=False`` (the /agents tree badges and the instruction list) first
        takes exact equality shortcuts: a suggestion that proposes what main
        already has is not pending, and one whose unchanged base differs from the
        proposal is pending. Any drifted remainder is still rebased before it is
        counted. This costs more than the historical optimistic badge sweep, but
        prevents a badge from claiming a review exists when the review pane has
        no actionable hunk.

        candidate_ids, when provided, restricts the (expensive) per-instruction
        hunk computation to that subset — used by the list path which already
        knows which rows are on screen.
        """
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent

        org_id = str(organization.id)
        if candidate_ids is not None and not candidate_ids:
            return set()

        from app.models.instruction_version import InstructionVersion as _IV
        from app.services.text_hunks import RebasedHunkCache, has_live_hunk_against_main

        # Batched equivalent of looping review_hunks() per instruction. Same
        # per-hunk rule (a suggestion build counts only if it yields a hunk that
        # isn't rejected and actually changes current main), but resolved with a
        # fixed handful of bulk queries + an in-memory diff pass instead of
        # O(instructions × builds) serialized round-trips.

        # (1) Every pending suggestion build, with its proposed version/text and
        #     build metadata (rejected_hunks + base_build_id are already-loaded
        #     columns, no lazy load). The WHERE already selects exactly the
        #     pending suggestion rows, so the candidate instruction ids are
        #     DERIVED from these rows — we deliberately do NOT additionally
        #     filter by a separately-materialized id list in the org-wide case:
        #     feeding a thousands-element IN(...) here made SQLite pick a
        #     pathological plan (~40x slower). candidate_ids (the on-screen
        #     subset, small) is the one case where narrowing helps, so it's
        #     applied then.
        sug_where = [
            InstructionBuild.is_main.is_(False),
            InstructionBuild.organization_id == org_id,
            InstructionBuild.deleted_at.is_(None),
            InstructionBuild.status.in_(["draft", "pending_approval"]),
            InstructionBuild.source.in_(["user", "ai", "git"]),
        ]
        if candidate_ids is not None:
            sug_where.append(BuildContent.instruction_id.in_([str(i) for i in candidate_ids]))

        # A build snapshots EVERY instruction, so the vast majority of a pending
        # build's contents are unchanged carry-over rows inherited from its base
        # build. Only the rows that actually differ from the base can produce a
        # hunk, and BuildContent.is_change already records which those are —
        # written when the row is created (BuildService._copy_build_contents /
        # add_to_build), not rediscovered here.
        #
        # This replaces an anti-join against the base build's snapshot, whose
        # cost scaled as (open draft builds × instructions) — the org-wide scan
        # that dominated the /agents tree's instruction badges. Same result set:
        # `is_change` is true exactly when the base build lacks that instruction
        # at that version, or the build has no base at all.
        sug_where.append(BuildContent.is_change.is_(True))

        sug_rows = (await db.execute(
            select(
                BuildContent.instruction_id,
                BuildContent.instruction_version_id,
                InstructionBuild,
                _IV.text,
            )
            .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
            .join(_IV, _IV.id == BuildContent.instruction_version_id)
            .where(and_(*sug_where))
        )).all()
        if not sug_rows:
            return set()

        # (2) Base text/version for each (base_build_id, instruction_id) pair
        #     the suggestions forked from — what _build_base_text() resolves per
        #     build. A build snapshots every instruction, so most pending
        #     BuildContent rows are inherited carry-over rows. If the proposed
        #     version is exactly the base version, there is no intended change;
        #     skip it before loading main text or running the word-level diff.
        base_pairs = {
            (str(build.base_build_id), str(iid))
            for iid, _proposed_vid, build, _proposed in sug_rows
            if build.base_build_id
        }
        base_text: dict = {}
        base_version: dict = {}
        if base_pairs:
            base_bids = {bid for bid, _ in base_pairs}
            base_iids = {iid for _, iid in base_pairs}
            for bid, iid, vid, txt in (await db.execute(
                select(
                    BuildContent.build_id,
                    BuildContent.instruction_id,
                    BuildContent.instruction_version_id,
                    _IV.text,
                )
                .join(_IV, _IV.id == BuildContent.instruction_version_id)
                .where(and_(
                    BuildContent.build_id.in_(base_bids),
                    BuildContent.instruction_id.in_(base_iids),
                ))
            )).all():
                key = (str(bid), str(iid))
                base_version[key] = str(vid)
                base_text[key] = txt or ""

        # (2b) Per-suggestion baselines (BuildContent.base_version_id), keyed by
        #      (suggestion build, instruction). Preferred over the fork-point
        #      pairs above, which go stale whenever main moves while a
        #      suggestion is open. Same bulk-query shape; one extra round trip.
        stamped_text: dict = {}
        stamped_version: dict = {}
        for bid, iid, bvid, txt in (await db.execute(
            select(
                BuildContent.build_id,
                BuildContent.instruction_id,
                BuildContent.base_version_id,
                _IV.text,
            )
            .join(_IV, _IV.id == BuildContent.base_version_id)
            .where(and_(
                BuildContent.build_id.in_({str(b.id) for _i, _v, b, _p in sug_rows}),
                BuildContent.instruction_id.in_({str(i) for i, _v, _b, _p in sug_rows}),
            ))
        )).all():
            key = (str(bid), str(iid))
            stamped_version[key] = str(bvid)
            stamped_text[key] = txt or ""

        def _base_of(build, iid: str) -> str:
            """Baseline text to diff this suggestion from — stamped if present,
            else the historical fork-point lookup."""
            key = (str(build.id), str(iid))
            if key in stamped_text:
                return stamped_text[key]
            return (
                base_text.get((str(build.base_build_id), str(iid)), "")
                if build.base_build_id else ""
            )

        changed_rows = []
        base_vid_of: dict = {}
        for iid, proposed_vid, build, proposed in sug_rows:
            effective_base_vid = stamped_version.get((str(build.id), str(iid)))
            if effective_base_vid is None and build.base_build_id:
                effective_base_vid = base_version.get((str(build.base_build_id), str(iid)))
            if effective_base_vid == str(proposed_vid):
                continue
            base_vid_of[(str(build.id), str(iid))] = effective_base_vid
            changed_rows.append((iid, build, proposed, proposed_vid))
        sug_rows = changed_rows
        if not sug_rows:
            return set()

        cand_ids = list({str(iid) for iid, _b, _t, _v in sug_rows})

        # (3) Live main text per candidate (authoritative is_main build content).
        #     Mirrors _main_text_of(): a candidate absent from the org's main
        #     build is NOT live — its baseline is empty text, so a NEW pending
        #     instruction counts as one whole-text insertion. Falling back to
        #     the live row (which caches the staged draft itself) would diff
        #     the proposal against its own text and hide it. The row fallback
        #     only applies to legacy orgs that predate main-build content.
        main_text: dict = {}
        main_vid: dict = {}
        for iid, vid, t in (await db.execute(
            select(BuildContent.instruction_id, BuildContent.instruction_version_id, _IV.text)
            .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
            .join(_IV, _IV.id == BuildContent.instruction_version_id)
            .where(and_(
                InstructionBuild.is_main.is_(True),
                InstructionBuild.organization_id == org_id,
                InstructionBuild.deleted_at.is_(None),
                BuildContent.instruction_id.in_(cand_ids),
            ))
        )).all():
            main_text[str(iid)] = t or ""
            main_vid[str(iid)] = str(vid) if vid else None
        missing_main = [i for i in cand_ids if i not in main_text]
        if missing_main:
            has_main_build = (await db.execute(
                select(InstructionBuild.id).where(and_(
                    InstructionBuild.organization_id == org_id,
                    InstructionBuild.is_main.is_(True),
                    InstructionBuild.deleted_at.is_(None),
                )).limit(1)
            )).scalar_one_or_none()
            if not has_main_build:
                for iid, vid, txt in (await db.execute(
                    select(Instruction.id, Instruction.current_version_id, Instruction.text)
                    .where(Instruction.id.in_(missing_main))
                )).all():
                    main_text[str(iid)] = txt or ""
                    main_vid[str(iid)] = str(vid) if vid else None

        # (3b) Field metadata for every proposal, its baseline and main — a
        #      status-only suggestion has no text change, so the text checks
        #      below would wave it through as "nothing pending".
        from app.services.field_changes import field_changes_against_main
        metas = await self._version_field_metas(
            db,
            [v for _i, _b, _t, v in sug_rows]
            + list(base_vid_of.values())
            + list(main_vid.values()),
        )

        def _has_live_field_change(build, iid: str, proposed_vid) -> bool:
            mv = main_vid.get(iid)
            bv = base_vid_of.get((str(build.id), iid))
            return bool(field_changes_against_main(
                metas.get(str(bv)) if bv else None,
                metas.get(str(proposed_vid)),
                metas.get(str(mv)) if mv else None,
                self._rejected_keys(build, iid),
            ))

        # (4) Pure-Python pass — no awaits in the loop.
        # Process conclusive unchanged-main suggestions first. Once one such row
        # marks an instruction pending, every other suggestion for that instruction
        # is skipped below. This avoids paying for an older/stale diff merely because
        # the database happened to return it before the cheap conclusive row.
        def _is_conclusive_pending(row) -> bool:
            row_iid, row_build, row_proposed, _row_pvid = row
            row_iid = str(row_iid)
            row_base = _base_of(row_build, row_iid)
            row_main = main_text.get(row_iid, "")
            return (
                row_base == row_main
                and (row_proposed or "") != row_base
                and not self._rejected_keys(row_build, row_iid)
            )

        sug_rows.sort(key=lambda row: not _is_conclusive_pending(row))
        pending: set = set()

        if not verify:
            # Unchanged-base rows are conclusive without diffing. Drifted rows
            # must be verified: otherwise badges advertise a pending review even
            # when the review pane has no actionable hunk, leaving users with an
            # impossible-to-clear state.
            cheap_cache = RebasedHunkCache()
            for iid, build, proposed, proposed_vid in sug_rows:
                iid = str(iid)
                if iid in pending:
                    continue
                # A row the per-hunk review fully settled (see
                # _settle_resolved_suggestion_rows) is conclusively not pending
                # while main and the proposal are the versions it was settled
                # against — without this, a drifted suggestion whose hunks all
                # collapsed would otherwise require another rebase before every
                # badge response after a reject-all.
                if self._settled_marker_matches(build, iid, proposed_vid):
                    continue
                # The instruction was deleted — this proposal is void for good.
                if self._voided_marker_matches(build, iid):
                    continue
                if _has_live_field_change(build, iid, proposed_vid):
                    pending.add(iid)
                    continue
                bt = _base_of(build, iid)
                mt = main_text.get(iid, "")
                pt = proposed or ""
                if pt == bt or pt == mt:
                    continue          # no intent / already applied — exact
                rejected = self._rejected_keys(build, iid)
                if bt == mt and not rejected:
                    pending.add(iid)  # exact: proposal differs from unchanged base
                    continue
                if has_live_hunk_against_main(bt, pt, mt, rejected, cache=cheap_cache):
                    pending.add(iid)
            return pending

        diff_cache = RebasedHunkCache()
        for iid, build, proposed, proposed_vid in sug_rows:
            iid = str(iid)
            if iid in pending:
                continue
            # Settled rows skip the (quadratic) rebase: the marker certifies the
            # exact same answer was already computed for this state.
            if self._settled_marker_matches(build, iid, proposed_vid):
                continue
            # The instruction was deleted — this proposal is void for good.
            if self._voided_marker_matches(build, iid):
                continue
            if _has_live_field_change(build, iid, proposed_vid):
                pending.add(iid)
                continue
            rejected = self._rejected_keys(build, iid)
            bt = _base_of(build, iid)
            if has_live_hunk_against_main(
                bt,
                proposed or "",
                main_text.get(iid, ""),
                rejected,
                cache=diff_cache,
            ):
                pending.add(iid)
        return pending

    async def accept_hunk(self, db: AsyncSession, instruction_id: str, *, build_id: str, hunk_key: str,
                          against_main_build_id: Optional[str],
                          against_main_version_id: Optional[str], organization: Organization, current_user: User):
        """Apply exactly the one hunk the reviewer saw."""

        return await self.accept_all_hunks(
            db,
            instruction_id,
            against_main_build_id=against_main_build_id,
            against_main_version_id=against_main_version_id,
            organization=organization,
            current_user=current_user,
            selected_hunks=[(str(build_id), str(hunk_key))],
        )

    async def _record_resolved_hunk(self, db: AsyncSession, build, instruction_id: str, hunk_key: str, action: str, *, commit: bool = True):
        from sqlalchemy.orm.attributes import flag_modified
        rej = list(build.rejected_hunks or [])
        if not any(r.get("key") == hunk_key and r.get("instruction_id") == str(instruction_id) for r in rej):
            rej.append({"instruction_id": str(instruction_id), "key": hunk_key, "action": action})
            build.rejected_hunks = rej
            flag_modified(build, "rejected_hunks")
            if commit:
                await db.commit()

    async def build_verdict(self, db: AsyncSession, instruction_id: str, build_id: str, *,
                            organization: Organization, current_user: User) -> Optional[dict]:
        """What a reviewer actually decided about ``build_id``'s change to
        ``instruction_id``: 'pending', 'accepted', 'rejected', or 'unknown'.

        Read from the recorded per-hunk actions (``build.rejected_hunks`` rows
        carry ``action`` — see _record_resolved_hunk), which is the only place
        the decision is written down. The UI used to infer it by comparing the
        live instruction text to the proposal and calling any mismatch a
        rejection, which collapsed three different states into one wrong label:
        genuinely rejected, still pending, and accepted-then-main-moved-on. It
        also defaulted to 'rejected' on a failed fetch, so uncertainty rendered
        as a confident accusation.

        'unknown' is deliberately distinct from 'rejected' — a build resolved
        before verdicts were recorded has no answer, and saying so is better
        than guessing.
        """
        # get_instruction (not _get_instruction_by_id): the visibility check
        # reads relationships that are lazy='raise' on the bare model. Same
        # pairing GET /pending-builds uses.
        existing = await self.get_instruction(db, instruction_id, organization, current_user)
        if existing is None:
            return None
        if not await self.user_can_view_instruction(db, existing, current_user, organization):
            return None
        build = await self.build_service.get_build(db, build_id)
        if not build or str(build.organization_id) != str(organization.id):
            return None

        actions = [
            r.get("action")
            for r in (getattr(build, "rejected_hunks", None) or [])
            if r.get("instruction_id") == str(instruction_id)
            and r.get("key") not in (SETTLED_HUNK_KEY, VOIDED_HUNK_KEY)
        ]
        accepted = sum(1 for a in actions if a == "accept")
        rejected = sum(1 for a in actions if a == "reject")

        # Anything still live to review outranks past per-hunk verdicts: a
        # partially-reviewed suggestion is still pending.
        review = await self.review_hunks(
            db, instruction_id, organization=organization, current_user=current_user
        )
        if review and any(str(s["build_id"]) == str(build_id) for s in review["suggestions"]):
            status = "pending"
        elif accepted:
            status = "accepted"
        elif rejected:
            status = "rejected"
        else:
            status = "unknown"
        return {"build_id": str(build_id), "status": status,
                "accepted_hunks": accepted, "rejected_hunks": rejected}

    @staticmethod
    def _voided_marker_matches(build, instruction_id: str) -> bool:
        """True when this build's proposal for `instruction_id` was voided by a
        delete. Unconditional — see VOIDED_HUNK_KEY."""
        for r in (getattr(build, "rejected_hunks", None) or []):
            if (r.get("instruction_id") == str(instruction_id)
                    and r.get("key") == VOIDED_HUNK_KEY):
                return True
        return False

    @staticmethod
    def _settled_marker_matches(build, instruction_id: str,
                                proposed_version_id: Optional[str]) -> bool:
        """True when this immutable proposal received a terminal verdict.

        Accept/reject is a decision about the proposed version, not about how
        long the then-current main stays unchanged. A later main edit must never
        resurrect an already reviewed suggestion. If the draft itself changes,
        its proposed version id changes and the marker correctly stops matching.
        """
        pv = str(proposed_version_id) if proposed_version_id else None
        for r in (getattr(build, "rejected_hunks", None) or []):
            if r.get("instruction_id") == str(instruction_id) and r.get("key") == SETTLED_HUNK_KEY:
                return r.get("proposed_version_id") == pv
        return False

    async def _org_has_main_build(self, db: AsyncSession, organization_id) -> bool:
        """True when the org keeps its live content in a main build at all.

        False for orgs that predate main-build content, where the cached
        instruction row / current version IS the live text. In such an org
        `_is_in_main_build` is False for EVERY instruction, live ones included,
        so its answer proves nothing on its own.
        """
        from app.models.instruction_build import InstructionBuild
        return (await db.execute(
            select(InstructionBuild.id).where(
                InstructionBuild.organization_id == str(organization_id),
                InstructionBuild.is_main == True,  # noqa: E712
                InstructionBuild.deleted_at == None,  # noqa: E711
            ).limit(1)
        )).scalar_one_or_none() is not None

    async def _is_in_main_build(self, db: AsyncSession, instruction) -> bool:
        """True when the live build carries this instruction."""
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        return (await db.execute(
            select(BuildContent.id)
            .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
            .where(
                InstructionBuild.is_main == True,  # noqa: E712
                InstructionBuild.organization_id == str(instruction.organization_id),
                InstructionBuild.deleted_at == None,  # noqa: E711
                BuildContent.instruction_id == str(instruction.id),
            ).limit(1)
        )).scalar_one_or_none() is not None

    # The one verdict reason callers match on: an instruction the main build
    # carries is simply live, the ordinary case, not a near miss worth
    # reporting. Matched by the backfill script — keep it a constant, not a
    # prose string two files have to agree on by hand.
    RETIREMENT_REASON_LIVE = "carried by the main build"

    async def _retirement_verdict(self, db: AsyncSession, instruction, *,
                                  organization: Organization) -> tuple[bool, str]:
        """The retirement DECISION and why, with no write of its own.

        Split from `_retire_rejected_create_suggestion` so the backfill script
        (`tools/agent/retire_rejected_instruction_drafts.py`) can report what it
        would do — and on what grounds — without re-implementing the rule and
        drifting from it. See that method's docstring for what each condition
        proves. The reason is narration for the report; the bool is the answer.
        """
        iid = str(instruction.id)
        if not await self._org_has_main_build(db, instruction.organization_id):
            return False, "org has no main build (legacy): absence proves nothing"
        if await self._is_in_main_build(db, instruction):
            return False, self.RETIREMENT_REASON_LIVE
        rows = await self._pending_suggestion_builds(db, iid, organization)
        if not rows:
            # No proposal to have rejected — leave unexplained state alone.
            return False, "no proposal on record"
        open_count = 0
        for build, _proposed_text, proposed_vid in rows:
            if self._voided_marker_matches(build, iid):
                continue
            pv = str(proposed_vid) if proposed_vid else None
            if not self._settled_marker_matches(build, iid, pv):
                open_count += 1  # still on the table somewhere
        if open_count:
            return False, f"{open_count} proposal(s) still open"
        return True, "every proposal for it was rejected; it never went live"

    async def _retire_rejected_create_suggestion(self, db: AsyncSession, instruction, *,
                                                 organization: Organization) -> bool:
        """Soft-delete an instruction whose CREATE suggestion was rejected outright.

        Rejecting an EDIT decides the edit; the live instruction is untouched.
        Rejecting the suggestion that would have INTRODUCED an instruction
        leaves nothing to review — but the draft row survived it, invisible on
        every build-scoped surface (which read the main build) while still
        answering ``search_instructions``. The agent kept finding rejected
        suggestions and reporting them as existing instructions, and the row
        count in chat drifted above what the Agents page shows. Retire the row
        instead of leaving it orphaned.

        Every condition must hold, and each is proven, never assumed: the org
        keeps its live content in a main build, the instruction is absent from
        that build, and every open proposal for it carries a terminal verdict.

        The main-build-exists check is what keeps this from eating live text.
        Absence from the main build only means "never went live" in an org that
        HAS a main build; in a legacy org (see `_main_text_of`) there is none,
        `_is_in_main_build` is False for EVERY row including live ones, and
        without this guard rejecting an EDIT to a published instruction would
        soft-delete the instruction the edit was written against.

        Deliberately NOT gated on `Instruction.status`: the MCP create path
        stages new instructions as "published" and lets the build carry the
        approval, so a status gate would skip exactly the orphans this exists
        to retire. Main-build membership, not status, is what "live" means here.
        """
        from datetime import datetime
        iid = str(instruction.id)
        may_retire, _why = await self._retirement_verdict(
            db, instruction, organization=organization,
        )
        if not may_retire:
            return False
        instruction.deleted_at = datetime.utcnow()
        await db.commit()
        logger.info(
            f"Retired instruction {iid}: its create suggestion was rejected and "
            f"it never reached the main build"
        )
        return True

    async def _settle_resolved_suggestion_rows(self, db: AsyncSession, instruction, *,
                                               organization: Organization,
                                               build_ids: Optional[set] = None) -> None:
        """Stamp every pending suggestion build that no longer has a live,
        unrejected hunk for `instruction` as SETTLED for that immutable proposed
        version.

        This is what makes an explicit accept/reject DURABLE on the badge
        surfaces. The marker also avoids repeatedly rebasing a drifted suggestion
        with no recorded resolutions, and a suggestion whose
        hunks all collapsed in the rebase (already applied / anchors gone)
        records NOTHING in a reject-all, because there is no live hunk to
        reject. Its build then kept the instruction counting as "pending
        review" forever: the review pane empties, the user rejects everything,
        and the amber "Pending review" badge survives every refresh. The
        settled marker gives the sweep a conclusive, zero-diff answer instead.

        The marker is review metadata only (it rides ``rejected_hunks``, whose
        keys never collide with real hunk keys) — the build's content snapshot
        is untouched, so publish/merge semantics don't change. It binds the
        proposed version id: later edits to main do not undo the review verdict,
        while a new proposal version is reviewed independently. Carry-over rows
        (proposed text == base text) are skipped, and ``build_ids`` scopes the
        pass to the builds a resolution actually touched so a build-scoped
        reject can't settle a sibling suggestion.
        """
        from sqlalchemy.orm.attributes import flag_modified
        from app.services.text_hunks import has_live_hunk_against_main, RebasedHunkCache
        from app.services.field_changes import field_changes_against_main, has_field_intent
        iid = str(instruction.id)
        main_text, main_vid, _meta = await self._main_text_of(db, instruction)
        mv = str(main_vid) if main_vid else None
        cache = RebasedHunkCache()
        changed = False
        for build, proposed_text, proposed_vid in await self._pending_suggestion_builds(db, iid, organization):
            if build_ids is not None and str(build.id) not in build_ids:
                continue
            pt = proposed_text or ""
            base_text = await self._build_base_text(db, build, iid)
            base_vid = await self._build_base_version_id(db, build, iid)
            metas = await self._version_field_metas(db, [proposed_vid, base_vid, main_vid])
            base_meta = metas.get(str(base_vid)) if base_vid else None
            proposed_meta = metas.get(str(proposed_vid))
            if pt == (base_text or "") and not has_field_intent(base_meta, proposed_meta):
                continue  # carry-over: no intended change to settle
            pv = str(proposed_vid) if proposed_vid else None
            if self._settled_marker_matches(build, iid, pv):
                continue  # already stamped for this exact state
            if field_changes_against_main(
                base_meta, proposed_meta, metas.get(mv) if mv else None,
                self._rejected_keys(build, iid),
            ):
                continue  # a field change (e.g. status) is still up for review
            if has_live_hunk_against_main(base_text, pt, main_text,
                                          self._rejected_keys(build, iid), cache=cache):
                continue  # still something to review — keep proposing it
            rej = [r for r in (build.rejected_hunks or [])
                   if not (r.get("instruction_id") == iid and r.get("key") == SETTLED_HUNK_KEY)]
            rej.append({"instruction_id": iid, "key": SETTLED_HUNK_KEY, "action": "settle",
                        "main_version_id": mv, "proposed_version_id": pv})
            build.rejected_hunks = rej
            flag_modified(build, "rejected_hunks")
            changed = True
        if changed:
            await db.commit()

    async def accept_all_hunks(self, db: AsyncSession, instruction_id: str, *,
                               against_main_build_id: Optional[str],
                               against_main_version_id: Optional[str], organization: Organization, current_user: User,
                               selected_hunks: Optional[list[tuple[str, str]]] = None):
        """Apply exactly the hunks rendered against one immutable main version.

        The caller supplies every ``(build_id, hunk_key)`` it displayed.  This
        method never discovers additional pending builds on the reviewer's
        behalf. Every requested hunk is revalidated against the same main
        snapshot, overlapping selections fail closed, and the final promotion
        uses a main-build compare-and-swap so a concurrent writer cannot turn a
        verified patch into a stale overwrite.
        """
        from app.services.text_hunks import hunk_is_resolved, rebased_hunks_against_main
        from app.services.field_changes import field_change_summary, is_field_key
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None, "not_found"
        main_text, main_vid, meta_src = await self._main_text_of(db, instruction)
        expected_main_build_id = str(against_main_build_id) if against_main_build_id else None
        current_main_build_id = await resolve_main_build_id(db, str(organization.id))
        current_main_build_id = str(current_main_build_id) if current_main_build_id else None
        expected_main_version_id = str(against_main_version_id) if against_main_version_id else None
        current_main_version_id = str(main_vid) if main_vid else None
        if (
            expected_main_build_id != current_main_build_id
            or expected_main_version_id != current_main_version_id
        ):
            return None, "stale"
        requested = [(str(bid), str(key)) for bid, key in (selected_hunks or [])]
        if not requested or len(set(requested)) != len(requested):
            # A duplicated (build, key) pair is a malformed request, not a race
            # — refreshing cannot fix it, so it must not claim "moved since you
            # viewed". Position-aware keys make duplicates impossible for a
            # well-behaved client; this now only guards direct API callers.
            return None, "invalid_selection"
        requested_build_ids = {bid for bid, _key in requested}

        rows = await self._pending_suggestion_builds(db, instruction_id, organization)  # newest first
        rows = [r for r in rows if str(r[0].id) in requested_build_ids]
        if {str(r[0].id) for r in rows} != requested_build_ids:
            return None, "stale"

        # Read ORM-backed values on the event loop; the worker receives only
        # immutable strings and sets.
        rebase_inputs = []
        for build, proposed_text, _vid in rows:
            rebase_inputs.append((
                await self._build_base_text(db, build, instruction_id),
                proposed_text or "",
                self._rejected_keys(build, instruction_id),
            ))
        row_build_ids = [str(build.id) for build, _text, _vid in rows]
        field_inputs = await self._live_field_changes_by_row(
            db, rows, instruction_id, main_vid,
        )

        def _validate_and_apply():
            # Returns (new_text, picked, fail_status); fail_status is None on
            # success, else "stale" (the on-screen state no longer exists —
            # refresh helps) or "invalid_selection" (the request itself is
            # unservable — refresh cannot help).
            available: dict[tuple[str, str], tuple[int, dict]] = {}
            for idx, (base_text, proposed_text, rejected) in enumerate(rebase_inputs):
                bid = row_build_ids[idx]
                rhs = [
                    h
                    for h in rebased_hunks_against_main(base_text, proposed_text, main_text)
                    if not hunk_is_resolved(h, rejected)
                ]
                for h in rhs + field_inputs[idx]:
                    pair = (bid, h["key"])
                    if pair in available:
                        return None, None, "invalid_selection"  # ambiguous key collision: fail closed
                    available[pair] = (idx, h)

            if any(pair not in available for pair in requested):
                return None, None, "stale"
            picked = [available[pair] for pair in requested]
            # Field changes carry no text span; they are applied to the new
            # version's metadata below. Two picks setting one field to
            # different values cannot both be honoured — fail closed.
            field_picks = [p for p in picked if is_field_key(p[1]["key"])]
            picked = [p for p in picked if not is_field_key(p[1]["key"])]
            seen_fields: dict = {}
            for _idx, fc in field_picks:
                if seen_fields.setdefault(fc["field"], fc["to"]) != fc["to"]:
                    return None, None, "invalid_selection"

            # The UI suppresses overlapping suggestions because it cannot show
            # both actions truthfully at one location. Enforce the same contract
            # server-side even for direct API callers.
            claimed: list[tuple[int, int]] = []
            for _idx, h in sorted(picked, key=lambda item: (item[1]["start"], item[1]["end"])):
                start, end = int(h["start"]), int(h["end"])
                point = start == end
                if any(
                    (start == cs if point and cs == ce else
                     (start > cs and start < ce) if point else
                     (cs > start and cs < end) if cs == ce else
                     (start < ce and end > cs))
                    for cs, ce in claimed
                ):
                    return None, None, "invalid_selection"
                claimed.append((start, end))

            text = main_text
            for _idx, h in sorted(picked, key=lambda item: item[1]["start"], reverse=True):
                start, end = int(h["start"]), int(h["end"])
                if main_text[start:end] != h["before"]:
                    return None, None, "stale"
                text = text[:start] + h["after"] + text[end:]
            return text, picked + field_picks, None

        async with _HUNK_CPU:
            new_text, picked, fail_status = await asyncio.to_thread(_validate_and_apply)
        if fail_status is not None:
            return None, fail_status
        if new_text is None or picked is None:
            return None, "stale"
        accepted_fields = {
            h["field"]: h["to"] for _idx, h in picked if is_field_key(h["key"])
        }
        if new_text == main_text and not accepted_fields:
            return None, "stale"

        accepted = [
            (rows[idx][0], h["key"],
             field_change_summary(h) if is_field_key(h["key"]) else h.get("after"))
            for idx, h in picked
        ]
        # Metadata comes from MAIN (the reviewer accepts hunks onto the live
        # instruction, not the suggestion's whole snapshot), except for the
        # field changes the reviewer explicitly accepted.
        new_status = accepted_fields.get(
            "status", (meta_src.status if meta_src else "published") or "published"
        )
        new_version = await self.version_service.create_version_from_data(
            db, instruction_id=instruction.id, text=new_text,
            title=(meta_src.title if meta_src else getattr(instruction, "title", None)),
            description=(meta_src.description if meta_src else getattr(instruction, "description", None)),
            structured_data=(meta_src.structured_data if meta_src else None), formatted_content=None,
            status=new_status,
            load_mode=accepted_fields.get(
                "load_mode",
                (meta_src.load_mode if meta_src else getattr(instruction, "load_mode", "always")) or "always",
            ),
            references_json=(meta_src.references_json if meta_src else None),
            data_source_ids=(meta_src.data_source_ids if meta_src else None),
            label_ids=(meta_src.label_ids if meta_src else None),
            category_ids=(meta_src.category_ids if meta_src else None),
            user_id=current_user.id,
        )
        nb = await self.build_service.create_build(db, organization.id, source="user", user_id=current_user.id, copy_from_main=True)
        await self.build_service.add_to_build(db, nb.id, instruction.id, new_version.id)
        await db.commit()
        finalized = await self._auto_finalize_build(
            db,
            nb,
            current_user,
            user_permissions,
            trigger_reliability=False,
            expected_main_build_id=expected_main_build_id,
            enforce_expected_main=True,
        )
        published_build_id = await resolve_main_build_id(db, str(organization.id))
        _published_text, published_version_id, _published_meta = await self._main_text_of(
            db, instruction
        )
        if (
            not finalized
            or str(published_build_id or "") != str(nb.id)
            or str(published_version_id or "") != str(new_version.id)
        ):
            # This build exists only to carry the exact review patch. If the
            # compare-and-swap loses (or the caller cannot publish), make sure
            # it cannot later surface as another pending suggestion.
            failed_build = await self.build_service.get_build(db, str(nb.id))
            if failed_build and not failed_build.is_main:
                failed_build.status = "rejected"
                await db.commit()
            return None, "stale"

        # promote_build only ever flips a row TO published (see its status
        # note), so an accepted deactivation is applied to the live row here,
        # after the compare-and-swap succeeded — never for a lost race.
        if "status" in accepted_fields:
            from sqlalchemy import update as sql_update
            await db.execute(
                sql_update(Instruction)
                .where(Instruction.id == str(instruction.id))
                .values(status=new_status)
            )
            await db.commit()

        # Only write review decisions after the compare-and-swap promotion
        # succeeds. A failed or racing action therefore remains retryable and
        # never claims that unseen content was accepted.
        for build, key, _snippet in accepted:
            await self._record_resolved_hunk(db, build, instruction_id, key, "accept", commit=False)
        await db.commit()
        # Main now carries the accepted changes — suggestions in scope with
        # nothing live left (accepted, rejected, or collapsed in the rebase)
        # are settled; stamp them so the badge sweep stops counting them.
        await self._settle_resolved_suggestion_rows(
            db, instruction, organization=organization,
            build_ids=requested_build_ids,
        )
        await self._emit_review_verdict_events(
            db, instruction=instruction,
            verdicts=[(b, "accept", snippet, key) for b, key, snippet in accepted],
            user=current_user,
        )
        return await self.get_instruction(db, instruction.id, organization, current_user), "ok"

    async def _emit_review_verdict_events(
        self, db: AsyncSession, *, instruction, verdicts: list, user,
    ) -> None:
        """Tell each conversation that produced a suggestion how its review went.

        ``verdicts`` is a list of ``(build, action, snippet, hunk_key)`` where
        action is 'accept' or 'reject'. An AI suggestion is authored inside a
        report — the build carries the ``agent_execution_id`` that made it — so
        the verdict belongs back in THAT conversation's session log, the same way
        a model switch or a scope change does. The agent reads it on its next
        natural turn: an accepted rule is confirmed, and a rejected one carries
        "do not re-suggest it" (INSTRUCTION_REJECTED is in EVENT_DURABLE
        precisely so that survives compaction — the rejection is the only
        channel carrying that signal).

        Grouped per (suggestion build, action), NOT per report: one instruction
        commonly carries several pending suggestions, and a session can produce
        several of them, so "an instruction was rejected" is ambiguous the moment
        there is more than one in flight. Each event therefore names the exact
        build, the proposed version (id AND the vN the reviewer saw), and the
        hunk keys it covers — enough to tell two verdicts on the same
        instruction apart, and to line an event up with a specific version in
        history. Accepting six hunks of ONE suggestion stays one verdict.

        Silent no-op when the suggestion has no originating report: user-authored
        and git-sync builds have no conversation to inform, and a reviewer
        resolving those should not manufacture one. Fire-and-forget throughout —
        a failed event write must never fail the accept/reject the user asked
        for (same posture as the audit and review-feed calls around it).
        """
        if not verdicts:
            return
        try:
            from app.models.agent_execution import AgentExecution
            from app.models.build_content import BuildContent
            from app.models.instruction_version import InstructionVersion as _IV
            from app.models.report import Report
            from app.ai.context.session_events import (
                INSTRUCTION_ACCEPTED, INSTRUCTION_REJECTED,
            )
            from app.services.session_event_service import SessionEventService

            iid = str(instruction.id)
            builds_by_id = {str(b.id): b for b, _a, _s, _k in verdicts}
            exec_ids = {
                str(b.agent_execution_id) for b in builds_by_id.values()
                if getattr(b, "agent_execution_id", None)
            }
            if not exec_ids:
                return
            report_by_exec = {
                str(eid): str(rid)
                for eid, rid in (await db.execute(
                    select(AgentExecution.id, AgentExecution.report_id)
                    .where(AgentExecution.id.in_(exec_ids))
                )).all()
                if rid
            }
            # The proposed version each suggestion is offering — what the
            # reviewer was actually looking at when they ruled on it.
            proposed = {
                str(bid): (str(vid), vnum)
                for bid, vid, vnum in (await db.execute(
                    select(BuildContent.build_id, _IV.id, _IV.version_number)
                    .join(_IV, _IV.id == BuildContent.instruction_version_id)
                    .where(BuildContent.build_id.in_(builds_by_id.keys()),
                           BuildContent.instruction_id == iid)
                )).all()
            }

            grouped: dict = {}
            for build, action, snippet, hunk_key in verdicts:
                bid = str(build.id)
                if not report_by_exec.get(
                    str(getattr(build, "agent_execution_id", "") or "")
                ):
                    continue
                entry = grouped.setdefault(
                    (bid, action), {"keys": [], "snippet": None}
                )
                if hunk_key:
                    entry["keys"].append(str(hunk_key))
                if entry["snippet"] is None and snippet:
                    entry["snippet"] = snippet

            for (bid, action), entry in grouped.items():
                build = builds_by_id[bid]
                rid = report_by_exec[str(build.agent_execution_id)]
                report = (await db.execute(
                    select(Report).where(Report.id == rid)
                )).scalars().first()
                if report is None:
                    continue
                version_id, version_number = proposed.get(bid, (None, None))
                meta = {
                    "title": getattr(instruction, "title", None),
                    "instruction_id": iid,
                    # Which suggestion — an instruction may carry several.
                    "build_id": bid,
                    "build_number": getattr(build, "build_number", None),
                    "version_id": version_id,
                    "version_number": version_number,
                    "hunk_keys": entry["keys"],
                    "count": len(entry["keys"]),
                }
                if action == "reject" and entry["snippet"]:
                    meta["snippet"] = entry["snippet"]
                await SessionEventService.emit_safe(
                    db, report=report, user=user, commit=False,
                    kind=(INSTRUCTION_ACCEPTED if action == "accept"
                          else INSTRUCTION_REJECTED),
                    meta=meta,
                    target_type="instruction_version" if version_id else "instruction",
                    target_id=version_id or iid,
                )
            await db.commit()
        except Exception:
            logger.warning(
                "[instructions] review verdict event emit failed", exc_info=True
            )

    async def _void_pending_suggestions(self, db: AsyncSession, instruction, *, organization: Organization) -> None:
        """Void every pending suggestion build for this instruction, and clear
        its Review-feed item. Called on delete: the org-wide pending sweep reads
        builds only (it never sees Instruction.deleted_at), so a leftover live
        suggestion build would keep a deleted instruction counting as "pending"
        forever.

        This used to rebase every suggestion (word-level 3-way difflib,
        quadratic in the text) purely to enumerate hunk keys and record each one
        rejected — for a row that is being removed. Nothing reads those keys
        afterwards: the instruction is gone, so "which hunk" is not a question
        anyone can ask. One unconditional void marker per build answers the only
        question the sweep asks, with no diff at all. Measured: 16-29s -> under a
        second on an instruction carrying 35 suggestions.

        Leaves the markers uncommitted — they ride the caller's commit (the
        review-feed resolve may commit earlier; both changes are final either
        way)."""
        from sqlalchemy.orm.attributes import flag_modified
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        iid = str(instruction.id)
        # Only builds that actually PROPOSE a change to this instruction. A build
        # snapshots the whole org, so _pending_suggestion_builds returns every
        # open build in the workspace — hundreds of them — almost all carrying
        # this instruction as an unchanged carry-over row that never made it
        # pending in the first place (the sweep filters on is_change). Marking
        # those would be hundreds of pointless JSON column rewrites per delete.
        builds = (await db.execute(
            select(InstructionBuild)
            .join(BuildContent, BuildContent.build_id == InstructionBuild.id)
            .where(
                BuildContent.instruction_id == iid,
                BuildContent.is_change.is_(True),
                InstructionBuild.organization_id == str(organization.id),
                InstructionBuild.is_main.is_(False),
                InstructionBuild.deleted_at.is_(None),
                InstructionBuild.status.in_(["draft", "pending_approval"]),
                InstructionBuild.source.in_(["user", "ai", "git"]),
            )
        )).scalars().all()
        for build in builds:
            if self._voided_marker_matches(build, iid):
                continue
            rej = list(build.rejected_hunks or [])
            rej.append({"instruction_id": iid, "key": VOIDED_HUNK_KEY, "action": "void"})
            build.rejected_hunks = rej
            flag_modified(build, "rejected_hunks")
        try:
            from app.services.review_service import review_service
            await review_service.resolve_for_instruction(db, organization_id=str(organization.id), instruction_id=iid,
                                                         how="suggestion_voided")
        except Exception:
            pass

    async def reject_all_hunks(self, db: AsyncSession, instruction_id: str, *,
                               organization: Organization, current_user: User,
                               against_main_build_id: Optional[str],
                               against_main_version_id: Optional[str],
                               selected_hunks: Optional[list[tuple[str, str]]] = None):
        """Reject exactly the hunks displayed against one main snapshot."""
        from app.services.text_hunks import (
            RebasedHunkCache,
            hunk_is_resolved,
            rebased_hunks_against_main,
        )
        from app.services.field_changes import field_change_summary, is_field_key
        instruction = await self._get_instruction_by_id(db, instruction_id, organization)
        if not instruction:
            return None, "not_found"
        main_text, main_vid, _meta = await self._main_text_of(db, instruction)
        current_main_build_id = await resolve_main_build_id(db, str(organization.id))
        if (
            (str(against_main_build_id) if against_main_build_id else None)
            != (str(current_main_build_id) if current_main_build_id else None)
            or (str(against_main_version_id) if against_main_version_id else None)
            != (str(main_vid) if main_vid else None)
        ):
            return None, "stale"
        requested = [(str(bid), str(key)) for bid, key in (selected_hunks or [])]
        if not requested or len(set(requested)) != len(requested):
            # Malformed request (see accept_all_hunks) — not a race.
            return None, "invalid_selection"
        requested_set = set(requested)
        requested_build_ids = {bid for bid, _key in requested}
        rows = await self._pending_suggestion_builds(db, instruction_id, organization)
        rows = [r for r in rows if str(r[0].id) in requested_build_ids]
        if {str(r[0].id) for r in rows} != requested_build_ids:
            return None, "stale"
        # Same shape as review_hunks: read the ORM here, rebase the whole batch in
        # one worker thread under _HUNK_CPU, sharing a single cache (every
        # suggestion rebases against the SAME main text, so the quadratic
        # (base, main) alignment is computed once rather than once per row).
        rebase_inputs = [
            (
                await self._build_base_text(db, build, instruction_id),
                proposed_text or "",
                self._rejected_keys(build, instruction_id),
            )
            for build, proposed_text, _v in rows
        ]
        row_build_ids = [str(build.id) for build, _text, _vid in rows]
        field_inputs = await self._live_field_changes_by_row(
            db, rows, instruction_id, main_vid,
        )

        def _selected_live_hunks():
            # Returns (selected, fail_status) — same status split as
            # accept_all_hunks's _validate_and_apply.
            cache = RebasedHunkCache()
            available: dict[tuple[str, str], tuple[int, dict]] = {}
            for idx, (base_text, proposed_text, rejected) in enumerate(rebase_inputs):
                live = [
                    h for h in rebased_hunks_against_main(
                        base_text, proposed_text, main_text, cache=cache
                    )
                    if not hunk_is_resolved(h, rejected)
                ]
                for h in live + field_inputs[idx]:
                    pair = (row_build_ids[idx], h["key"])
                    if pair in available:
                        return None, "invalid_selection"
                    available[pair] = (idx, h)
            if any(pair not in available for pair in requested_set):
                return None, "stale"
            return [available[pair] for pair in requested], None

        async with _HUNK_CPU:
            selected, fail_status = await asyncio.to_thread(_selected_live_hunks)
        if selected is None:
            return None, fail_status or "stale"

        verdicts = []
        for idx, h in selected:
            build = rows[idx][0]
            await self._record_resolved_hunk(
                db, build, instruction_id, h["key"], "reject", commit=False
            )
            snippet = field_change_summary(h) if is_field_key(h["key"]) else h.get("after")
            verdicts.append((build, "reject", snippet, h["key"]))
        await db.commit()
        # Every live hunk in scope is now rejected — nothing is left to propose,
        # so stamp the settled rows. Without this a build whose hunks all
        # collapsed in the rebase (nothing live to record a rejection against)
        # can be answered conclusively without repeating that rebase forever.
        await self._settle_resolved_suggestion_rows(
            db, instruction, organization=organization,
            build_ids=requested_build_ids,
        )
        try:
            remaining = await self.review_hunks(
                db, instruction_id, organization=organization, current_user=current_user
            )
            resolved_all = bool(remaining) and not remaining.get("suggestions")
            if resolved_all:
                from app.services.review_service import review_service
                await review_service.resolve_for_instruction(
                    db, organization_id=str(organization.id), instruction_id=str(instruction_id),
                    how="suggestion_rejected", by_user_id=str(current_user.id) if current_user else None,
                )
        except Exception:
            pass
        await self._emit_review_verdict_events(
            db, instruction=instruction, verdicts=verdicts, user=current_user,
        )
        # Read the response BEFORE any retirement below: the caller asked to
        # reject a change, and answering its own request with a 404 because the
        # row it named is now gone would read as a failure.
        resolved = await self.get_instruction(db, instruction.id, organization, current_user)
        try:
            await self._retire_rejected_create_suggestion(
                db, instruction, organization=organization,
            )
        except Exception as e:
            # A leftover draft row is untidy, not broken — never fail the reject.
            logger.warning(f"Failed to retire rejected create suggestion {instruction_id}: {e}")
        return resolved, "ok"

    async def reject_hunk(self, db: AsyncSession, instruction_id: str, *, build_id: str, hunk_key: str,
                          against_main_build_id: Optional[str],
                          against_main_version_id: Optional[str],
                          organization: Organization, current_user: User):
        """Reject exactly the one hunk the reviewer saw."""

        return await self.reject_all_hunks(
            db,
            instruction_id,
            organization=organization,
            current_user=current_user,
            against_main_build_id=against_main_build_id,
            against_main_version_id=against_main_version_id,
            selected_hunks=[(str(build_id), str(hunk_key))],
        )

    async def _build_instruction_text(self, db: AsyncSession, build_id: str, instruction_id: str) -> Optional[str]:
        """Text of `instruction_id`'s version inside `build_id` (the proposed snapshot)."""
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion as _IV
        row = (await db.execute(
            select(_IV.text).join(BuildContent, BuildContent.instruction_version_id == _IV.id)
            .where(BuildContent.build_id == build_id, BuildContent.instruction_id == instruction_id)
            .limit(1)
        )).first()
        return (row[0] or "") if row else None

    async def enhance_instruction(
        self,
        db: AsyncSession, 
        instruction_data: InstructionCreate, 
        organization: Organization,
        current_user: User
    ) -> Optional[str]:
        """Enhance an instruction with AI"""
        instruction_text = instruction_data.text
        
        data_source_context = await self._build_data_source_context(
            db,
            organization,
            instruction_data.data_source_ids or [],
            current_user=current_user,
        )

        instructions_builder = InstructionContextBuilder(db, organization)
        instructions_context = await instructions_builder.build()
        instructions_context = instructions_context.render()

        small_model = await self.llm_service.get_default_model(db, organization, current_user, is_small=True)
        org_settings = await OrganizationSettingsService().get_settings(db, organization, current_user)
        suggest_instructions = SuggestInstructions(
            model=small_model,
            organization_settings=org_settings,
            usage_session_maker=async_session_maker,
        )
        enhanced_instruction_text = await suggest_instructions.enhance_instruction(
            instruction_text,
            instructions_context,
            data_source_context
        )

        
        if not enhanced_instruction_text:
            raise HTTPException(status_code=400, detail="Failed to enhance instruction")
        
        return enhanced_instruction_text.get("enhanced_instruction", None)




    async def delete_instruction(
        self,
        db: AsyncSession,
        instruction_id: str,
        organization: Organization,
        current_user: User,
    ) -> bool:
        """Delete an instruction (soft delete)"""
        
        # Get user permissions for auto-publish check
        user_permissions = await self._get_user_permissions(db, current_user, organization)

        result = await db.execute(
            select(Instruction).where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.organization_id == organization.id
                )
            )
        )
        instruction = result.scalar_one_or_none()

        if not instruction:
            raise HTTPException(status_code=404, detail="Instruction not found")

        # Permission check is handled by the decorator, so we can proceed with deletion
        # Void live suggestion builds BEFORE the soft delete (the reject path
        # resolves rows through queries that filter deleted_at) so the deleted
        # instruction stops counting as a pending change everywhere.
        try:
            await self._void_pending_suggestions(db, instruction, organization=organization)
        except Exception as e:
            logger.warning(f"Failed to void pending suggestions for deleted instruction {instruction_id}: {e}")

        # Soft delete (using BaseSchema's soft delete functionality)
        from datetime import datetime
        instruction.deleted_at = datetime.utcnow()
        await db.commit()
        
        # === Build System Integration ===
        # Create a new build that removes this instruction
        try:
            build = await self.build_service.get_or_create_draft_build(
                db, organization.id, source='user', user_id=current_user.id
            )
            
            # Remove the instruction from the build
            await self.build_service.remove_from_build(db, build.id, instruction_id)
            await db.commit()
            
            # Auto-finalize to reflect deletion in main build
            await self._auto_finalize_build(db, build, current_user, user_permissions)
            
            # Auto-promote delete builds since the delete already took effect via deleted_at
            await db.refresh(build)
            if build.status == 'approved' and not build.is_main:
                await self.build_service.promote_build(db, build.id, user_id=current_user.id)
                logger.debug(f"Auto-promoted delete build {build.id} to main")
            
            logger.debug(f"Removed instruction {instruction_id} from build {build.id}")
        except Exception as e:
            logger.warning(f"Failed to update build for deleted instruction {instruction_id}: {e}")
            # Don't fail the deletion if build update fails

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="instruction.deleted",
                user_id=str(current_user.id),
                resource_type="instruction",
                resource_id=str(instruction.id),
                details={"title": instruction.title},
            )
        except Exception:
            pass

        return True
    
    async def increment_thumbs_up(
        self, 
        db: AsyncSession, 
        instruction_id: str, 
        organization: Organization,
        current_user: User
    ) -> InstructionSchema:
        """Increment thumbs up count for an instruction"""
        
        result = await db.execute(
            select(Instruction).where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.organization_id == organization.id
                )
            )
        )
        instruction = result.scalar_one_or_none()
        
        if not instruction:
            raise HTTPException(status_code=404, detail="Instruction not found")
        
        instruction.thumbs_up += 1
        await db.commit()
        await db.refresh(instruction, ["user", "data_sources", "reviewed_by"])
        return InstructionSchema.from_orm(instruction)

    async def bulk_update_instructions(
        self,
        db: AsyncSession,
        bulk_update,  # InstructionBulkUpdate
        current_user: User,
        organization: Organization,
    ) -> dict:
        """Bulk update multiple instructions (admin only)"""
        from app.schemas.instruction_schema import InstructionBulkResponse
        from app.models.instruction_label import InstructionLabel
        
        # Get user permissions for auto-publish check
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        
        updated_count = 0
        failed_ids = []
        
        # Fetch all instructions by IDs with relationships needed for versioning
        result = await db.execute(
            select(Instruction)
            .options(
                selectinload(Instruction.labels),
                selectinload(Instruction.data_sources),
                selectinload(Instruction.references),
            )
            .where(
                and_(
                    Instruction.id.in_(bulk_update.ids),
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        instructions = result.scalars().all()
        
        # Build a set of found IDs
        found_ids = {str(inst.id) for inst in instructions}
        
        # Track which IDs were not found
        for req_id in bulk_update.ids:
            if req_id not in found_ids:
                failed_ids.append(req_id)
        
        # Fetch labels if needed
        labels_to_set = None  # None means no change, empty list means clear labels
        labels_to_add = []
        labels_to_remove_ids = set()
        
        if bulk_update.set_label_ids is not None:  # Empty list is valid (= clear labels)
            if bulk_update.set_label_ids:
                label_result = await db.execute(
                    select(InstructionLabel).where(
                        and_(
                            InstructionLabel.id.in_(bulk_update.set_label_ids),
                            InstructionLabel.organization_id == organization.id
                        )
                    )
                )
                labels_to_set = label_result.scalars().all()
            else:
                labels_to_set = []  # Clear all labels
        
        if bulk_update.add_label_ids:
            label_result = await db.execute(
                select(InstructionLabel).where(
                    and_(
                        InstructionLabel.id.in_(bulk_update.add_label_ids),
                        InstructionLabel.organization_id == organization.id
                    )
                )
            )
            labels_to_add = label_result.scalars().all()
        
        if bulk_update.remove_label_ids:
            labels_to_remove_ids = set(bulk_update.remove_label_ids)
        
        # Fetch data sources if needed for scope updates
        data_sources_to_set = None  # None means no change, empty list means make global
        data_sources_to_add = []
        data_sources_to_remove_ids = set()
        
        if bulk_update.set_data_source_ids is not None:  # Empty list is valid (= make global)
            if bulk_update.set_data_source_ids:
                ds_result = await db.execute(
                    select(DataSource).where(
                        and_(
                            DataSource.id.in_(bulk_update.set_data_source_ids),
                            DataSource.organization_id == organization.id
                        )
                    )
                )
                data_sources_to_set = ds_result.scalars().all()
                if len(data_sources_to_set) != len(set(bulk_update.set_data_source_ids)):
                    raise HTTPException(422, "Unknown agent target")
            else:
                data_sources_to_set = []  # Clear all = make global
        
        if bulk_update.add_data_source_ids:
            ds_result = await db.execute(
                select(DataSource).where(
                    and_(
                        DataSource.id.in_(bulk_update.add_data_source_ids),
                        DataSource.organization_id == organization.id
                    )
                )
            )
            data_sources_to_add = ds_result.scalars().all()
        
        if bulk_update.remove_data_source_ids:
            data_sources_to_remove_ids = set(bulk_update.remove_data_source_ids)
        
        # === Build System Integration ===
        # Create a single build for all bulk updates
        bulk_build = None
        try:
            bulk_build = await self.build_service.get_or_create_draft_build(
                db, organization.id, source='user', user_id=current_user.id
            )
            logger.debug(f"Created bulk update build {bulk_build.id}")
        except Exception as build_error:
            logger.warning(f"Failed to create bulk update build: {build_error}")
        
        # Track instructions that were actually modified for versioning
        # Only content changes (status, load_mode, data_sources) trigger builds
        # Label changes are metadata only - no build needed
        modified_instructions = []
        
        # Apply updates
        for instruction in instructions:
            try:
                content_modified = False  # Changes that need builds (status, load_mode, data_sources)
                metadata_modified = False  # Changes that don't need builds (labels)

                # A folder-created rule is never widened to global, so removing its
                # last agent while it sits in no folder would leave it applying to
                # nobody. Refuse it before touching anything (same rule as the
                # folder route's last-folder detach).
                if instruction.owner_folder_id and (data_sources_to_set is not None or data_sources_to_remove_ids):
                    from app.services.folder_knowledge import instruction_folder_ids as _folder_ids
                    after = {str(ds.id) for ds in (data_sources_to_set if data_sources_to_set is not None else instruction.data_sources)}
                    after |= {str(ds.id) for ds in data_sources_to_add}
                    after -= {str(i) for i in (data_sources_to_remove_ids or [])}
                    if instruction.data_sources and not after and not await _folder_ids(db, instruction.id):
                        failed_ids.append(str(instruction.id))
                        continue

                # Update status (simplified - no dual-status handling) - CONTENT CHANGE
                if bulk_update.status:
                    instruction.status = bulk_update.status
                    content_modified = True
                
                # Update load mode - CONTENT CHANGE
                if bulk_update.load_mode:
                    instruction.load_mode = bulk_update.load_mode
                    content_modified = True

                # Skills always use 'intelligent' (smart) retrieval. Override any
                # bulk-applied load_mode for skills so they can't be forced to
                # 'always'/'disabled'.
                if getattr(instruction, "kind", "instruction") == "skill" \
                        and instruction.load_mode != "intelligent":
                    instruction.load_mode = "intelligent"
                    content_modified = True

                # Set labels (replace all) - METADATA ONLY, no build
                if labels_to_set is not None:
                    instruction.labels = list(labels_to_set)
                    metadata_modified = True
                
                # Add labels - METADATA ONLY, no build
                for label in labels_to_add:
                    if label not in instruction.labels:
                        instruction.labels.append(label)
                        metadata_modified = True
                
                # Remove labels - METADATA ONLY, no build
                if labels_to_remove_ids:
                    original_count = len(instruction.labels)
                    instruction.labels = [
                        lbl for lbl in instruction.labels 
                        if str(lbl.id) not in labels_to_remove_ids
                    ]
                    if len(instruction.labels) != original_count:
                        metadata_modified = True
                
                # Set data sources (replace all) - CONTENT CHANGE
                if data_sources_to_set is not None:
                    instruction.data_sources = list(data_sources_to_set)
                    content_modified = True
                
                # Add data sources - CONTENT CHANGE
                for ds in data_sources_to_add:
                    if ds not in instruction.data_sources:
                        instruction.data_sources.append(ds)
                        content_modified = True
                
                # Remove data sources - CONTENT CHANGE
                removed_agent_target = False
                if data_sources_to_remove_ids:
                    original_count = len(instruction.data_sources)
                    instruction.data_sources = [
                        ds for ds in instruction.data_sources 
                        if str(ds.id) not in data_sources_to_remove_ids
                    ]
                    removed_agent_target = len(instruction.data_sources) != original_count
                    if removed_agent_target:
                        content_modified = True
                
                if (data_sources_to_set is not None or data_sources_to_add or data_sources_to_remove_ids):
                    from app.services.folder_knowledge import instruction_folder_ids
                    if instruction.data_sources:
                        instruction.scope_mode = "targeted"
                    elif bulk_update.set_data_source_ids == [] or removed_agent_target:
                        folder_ids = await instruction_folder_ids(db, instruction.id)
                        instruction.scope_mode = "targeted" if folder_ids or instruction.owner_folder_id else "global"

                # Only track for build if content was modified
                if content_modified:
                    modified_instructions.append(instruction)
                
                # Count as updated if anything changed
                if content_modified or metadata_modified:
                    updated_count += 1
            except Exception:
                failed_ids.append(str(instruction.id))
        
        await db.commit()
        
        # === Create versions and add to build ===
        if bulk_build and modified_instructions:
            try:
                for instruction in modified_instructions:
                    # Re-fetch with fresh relationships
                    fresh_result = await db.execute(
                        select(Instruction)
                        .options(
                            selectinload(Instruction.labels),
                            selectinload(Instruction.data_sources),
                            selectinload(Instruction.references),
                        )
                        .where(Instruction.id == instruction.id)
                    )
                    fresh_instruction = fresh_result.scalar_one()
                    
                    # Create version
                    version = await self.version_service.create_version(
                        db, fresh_instruction, user_id=current_user.id
                    )
                    fresh_instruction.current_version_id = version.id
                    
                    # Add to build
                    await self.build_service.add_to_build(
                        db, bulk_build.id, fresh_instruction.id, version.id
                    )
                
                await db.commit()
                
                # Finalize the build
                await self._auto_finalize_build(db, bulk_build, current_user, user_permissions)
                logger.debug(f"Finalized bulk update build {bulk_build.id} with {len(modified_instructions)} instructions")
            except Exception as version_error:
                logger.warning(f"Failed to create versions for bulk update: {version_error}")
        
        return InstructionBulkResponse(
            updated_count=updated_count,
            failed_ids=failed_ids,
            message=f"Successfully updated {updated_count} instructions"
        )

    async def bulk_delete_instructions(
        self,
        db: AsyncSession,
        instruction_ids: List[str],
        current_user: User,
        organization: Organization,
    ) -> dict:
        """Bulk delete multiple instructions (soft delete) with a single build"""
        from app.schemas.instruction_schema import InstructionBulkResponse
        
        # Get user permissions for auto-publish check
        user_permissions = await self._get_user_permissions(db, current_user, organization)
        
        deleted_count = 0
        failed_ids = []
        
        # Fetch all instructions by IDs
        result = await db.execute(
            select(Instruction)
            .where(
                and_(
                    Instruction.id.in_(instruction_ids),
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        instructions = result.scalars().all()
        
        # Track which IDs were not found
        found_ids = {str(inst.id) for inst in instructions}
        for req_id in instruction_ids:
            if req_id not in found_ids:
                failed_ids.append(req_id)
        
        # === Build System Integration ===
        # Create a single build for all bulk deletions
        bulk_build = None
        try:
            bulk_build = await self.build_service.get_or_create_draft_build(
                db, organization.id, source='user', user_id=current_user.id
            )
            logger.debug(f"Created bulk delete build {bulk_build.id}")
        except Exception as build_error:
            logger.warning(f"Failed to create bulk delete build: {build_error}")
        
        # Apply soft deletes
        for instruction in instructions:
            try:
                # Void live suggestion builds first — same reason as the single
                # delete: the pending sweep never sees deleted_at.
                try:
                    await self._void_pending_suggestions(db, instruction, organization=organization)
                except Exception as e:
                    logger.warning(f"Failed to void pending suggestions for deleted instruction {instruction.id}: {e}")

                instruction.deleted_at = datetime.utcnow()

                # Remove from build if we have one
                if bulk_build:
                    try:
                        await self.build_service.remove_from_build(db, bulk_build.id, str(instruction.id))
                    except Exception as e:
                        logger.warning(f"Failed to remove instruction {instruction.id} from build: {e}")
                
                deleted_count += 1
            except Exception as e:
                failed_ids.append(str(instruction.id))
                logger.warning(f"Failed to delete instruction {instruction.id}: {e}")
        
        await db.commit()
        
        # Finalize and promote the build (delete is immediate, so build should reflect that)
        if bulk_build:
            try:
                await self._auto_finalize_build(db, bulk_build, current_user, user_permissions)
                
                # Auto-promote delete builds since the delete already took effect via deleted_at
                await db.refresh(bulk_build)
                if bulk_build.status == 'approved' and not bulk_build.is_main:
                    await self.build_service.promote_build(db, bulk_build.id, user_id=current_user.id)
                    logger.debug(f"Auto-promoted bulk delete build {bulk_build.id} to main")
            except Exception as finalize_error:
                logger.warning(f"Failed to finalize/promote bulk delete build: {finalize_error}")
        
        return InstructionBulkResponse(
            updated_count=deleted_count,
            failed_ids=failed_ids,
            message=f"Successfully deleted {deleted_count} instructions"
        )
    
    async def get_instructions_for_data_source(
        self, 
        db: AsyncSession, 
        data_source_id: str, 
        organization: Organization,
        current_user: User,
        status: str = "published"
    ) -> List[InstructionListSchema]:
        """Get all instructions that apply to a specific data source (including global ones)"""
        
        # Validate data source exists
        await self._validate_data_sources(db, [data_source_id], organization)
        
        query = (
            select(Instruction)
            .options(
                selectinload(Instruction.user),
                selectinload(Instruction.data_sources).options(
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.primary_instruction),
                ),
                selectinload(Instruction.reviewed_by),
                selectinload(Instruction.references),
                selectinload(Instruction.labels),
            )
            .where(
                and_(
                    Instruction.organization_id == organization.id,
                    Instruction.status == status,
                    Instruction.deleted_at == None,
                    # Either applies to this data source or is global (no data sources)
                    (Instruction.data_sources.any(DataSource.id == data_source_id)) |
                    ((~Instruction.data_sources.any() & (Instruction.scope_mode == "global")))
                )
            )
        ).order_by(Instruction.created_at.desc())
        
        result = await db.execute(query)
        instructions = result.scalars().all()
        schemas = [InstructionSchema.from_orm(instruction) for instruction in instructions]

        # Post-filter by per-user table accessibility
        if current_user:
            schemas = await self._filter_list_items_by_table_accessibility(
                db, schemas, str(current_user.id)
            )

        return schemas

    async def get_instructions_by_report(
        self,
        db: AsyncSession,
        report_id: str,
        organization: Organization,
    ) -> List[dict]:
        """Get all instructions created OR edited during this report's agent sessions.

        Union of two sources:
        - Instructions whose `agent_execution_id` matches one of this report's
          agent executions (covers creates).
        - Instructions touched by any InstructionBuild whose `agent_execution_id`
          matches one of this report's agent executions (covers edits — an edit
          adds a new version to the build without changing the instruction row's
          original `agent_execution_id`).
        """
        from app.models.agent_execution import AgentExecution
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent

        # 1. Instructions created in this report's sessions.
        created_subq = (
            select(Instruction.id)
            .join(AgentExecution, Instruction.agent_execution_id == AgentExecution.id)
            .where(AgentExecution.report_id == report_id)
        )

        # 2. Instructions edited in this report's sessions — i.e. BuildContent
        #    rows in a report-tied build whose (instruction_id, version_id)
        #    pair is NOT in the main build. Builds created by sessions inherit
        #    every main instruction via copy_from_main=True; without filtering
        #    that out we'd return every instruction in the org.
        from sqlalchemy.orm import aliased
        BC = aliased(BuildContent)
        MAIN_BC = aliased(BuildContent)
        # Each organization has at most one live main build (enforced by
        # uq_instruction_builds_one_main_per_org). Express it as a scalar so
        # PostgreSQL can probe BuildContent by the complete
        # (instruction, version, build) key instead of joining every historical
        # build that contains the same instruction version.
        main_build_id_subq = (
            select(InstructionBuild.id).where(
                and_(
                    InstructionBuild.organization_id == organization.id,
                    InstructionBuild.is_main.is_(True),
                    InstructionBuild.deleted_at.is_(None),
                )
            ).scalar_subquery()
        )
        edited_subq = (
            select(BC.instruction_id)
            .join(InstructionBuild, InstructionBuild.id == BC.build_id)
            .join(AgentExecution, AgentExecution.id == InstructionBuild.agent_execution_id)
            .outerjoin(
                MAIN_BC,
                and_(
                    MAIN_BC.instruction_id == BC.instruction_id,
                    MAIN_BC.instruction_version_id == BC.instruction_version_id,
                    MAIN_BC.build_id == main_build_id_subq,
                ),
            )
            .where(
                and_(
                    AgentExecution.report_id == report_id,
                    MAIN_BC.id.is_(None),  # pair not in main = a truly new version
                )
            )
        )

        # This endpoint backs the report Summary list, which renders only id,
        # title and category. Selecting full Instruction ORM rows caused
        # Pydantic to hydrate users, references, labels, agents, connections and
        # memberships for every item, producing hundreds of kilobytes of data
        # the page immediately discarded.
        query = (
            select(Instruction.id, Instruction.title, Instruction.category)
            .where(
                and_(
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None,
                    or_(
                        Instruction.id.in_(created_subq),
                        Instruction.id.in_(edited_subq),
                    ),
                )
            )
            .order_by(Instruction.created_at.asc())
        )

        result = await db.execute(query)
        return [
            {"id": str(instruction_id), "title": title, "category": category}
            for instruction_id, title, category in result.all()
        ]

    async def _validate_data_sources(
        self,
        db: AsyncSession,
        data_source_ids: List[str],
        organization: Organization
    ):
        """Validate that all data source IDs exist and belong to the organization"""
        
        if not data_source_ids:
            return
        
        result = await db.execute(
            select(DataSource).where(
                and_(
                    DataSource.id.in_(data_source_ids),
                    DataSource.organization_id == organization.id
                )
            )
        )
        found_data_sources = result.scalars().all()
        
        if len(found_data_sources) != len(data_source_ids):
            found_ids = {ds.id for ds in found_data_sources}
            missing_ids = set(data_source_ids) - found_ids
            raise HTTPException(
                status_code=400, 
                detail=f"Data sources not found: {list(missing_ids)}"
            )
    
    async def _associate_data_sources(
        self, 
        db: AsyncSession, 
        instruction: Instruction, 
        data_source_ids: List[str]
    ):
        """Associate instruction with data sources"""
        
        if not data_source_ids:
            return
        
        # Get data source objects
        result = await db.execute(
            select(DataSource).where(DataSource.id.in_(data_source_ids))
        )
        data_sources = result.scalars().all()
        
        # Associate with instruction
        instruction.data_sources = data_sources
        await db.commit()
    
    async def _update_data_source_associations(
        self, 
        db: AsyncSession, 
        instruction: Instruction, 
        data_source_ids: List[str]
    ):
        """Update data source associations for an instruction"""
        
        from app.services.folder_knowledge import instruction_folder_ids
        instruction.scope_mode = "targeted" if data_source_ids or await instruction_folder_ids(db, instruction.id) else "global"
        # Clear existing associations
        instruction.data_sources.clear()
        
        # Add new associations if provided
        if data_source_ids:
            result = await db.execute(
                select(DataSource).where(DataSource.id.in_(data_source_ids))
            )
            data_sources = result.scalars().all()
            instruction.data_sources = data_sources
        
        await db.flush()

    async def _validate_labels(
        self,
        db: AsyncSession,
        label_ids: List[str],
        organization: Organization,
    ):
        """Validate that labels exist and belong to the organization."""
        if not label_ids:
            return

        requested_ids = {label_id for label_id in label_ids if label_id}
        if not requested_ids:
            return

        result = await db.execute(
            select(InstructionLabel).where(
                and_(
                    InstructionLabel.id.in_(requested_ids),
                    InstructionLabel.organization_id == organization.id,
                    InstructionLabel.deleted_at == None,
                )
            )
        )
        found_labels = result.scalars().all()
        found_ids = {label.id for label in found_labels}
        missing_ids = requested_ids - found_ids
        if missing_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Labels not found: {list(missing_ids)}",
            )

    async def _associate_labels(
        self,
        db: AsyncSession,
        instruction: Instruction,
        label_ids: List[str],
    ):
        """Associate instruction with labels during creation."""
        if not label_ids:
            return

        result = await db.execute(
            select(InstructionLabel).where(
                and_(
                    InstructionLabel.id.in_(label_ids),
                    InstructionLabel.organization_id == instruction.organization_id,
                    InstructionLabel.deleted_at == None,
                )
            )
        )
        labels = result.scalars().all()
        instruction.labels = labels
        await db.commit()

    async def _update_label_associations(
        self,
        db: AsyncSession,
        instruction: Instruction,
        label_ids: Optional[List[str]],
    ):
        """Replace label associations for an instruction."""
        instruction.labels.clear()

        if label_ids:
            result = await db.execute(
                select(InstructionLabel).where(
                    and_(
                        InstructionLabel.id.in_(label_ids),
                        InstructionLabel.organization_id == instruction.organization_id,
                        InstructionLabel.deleted_at == None,
                    )
                )
            )
            instruction.labels = result.scalars().all()

        await db.flush()

    async def _get_instruction_for_user(
        self, 
        db: AsyncSession, 
        instruction_id: str, 
        user: User, 
        organization: Organization
    ) -> Instruction:
        """Get instruction that belongs to the user"""
        
        result = await db.execute(
            select(Instruction).where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.user_id == user.id,
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        instruction = result.scalar_one_or_none()
        
        if not instruction:
            raise HTTPException(status_code=404, detail="Instruction not found")
        
        return instruction

    # Fields an edit may touch, by what they govern. Content is "what the
    # instruction says"; governance is "how/whether the agent applies it".
    # Scope (data_source_ids) is enforced by the route, which checks the union
    # of the old and new agents before calling in.
    CONTENT_FIELDS = ('text', 'title', 'description', 'category', 'kind',
                      'is_seen', 'can_user_toggle')
    GOVERNANCE_FIELDS = ('load_mode', 'status', 'applicable_modes',
                         'applicable_channels')

    async def _determine_update_type(
        self, db: AsyncSession, instruction: Instruction,
        instruction_data: InstructionUpdate, current_user: User,
        organization: Organization, user_permissions: set,
    ) -> str:
        """Which edit tier the caller holds over THIS instruction.

        Three tiers, matching the route gate (which already checks per-agent
        `manage_instructions` before we get here):

        - ``admin_edit``  — org-level authority: anything, including globals.
        - ``agent_edit``  — per-agent manager: content AND governance
          (load_mode, status, applicable_*) on instructions attached only to
          agents they manage. Not authorship-dependent: a co-manager of the
          agent may edit an instruction the AI or a colleague wrote.
        - ``owner_edit``  — the author of an instruction attached to no agent.
          Content only: a scope-less instruction reaches every agent, so its
          governance stays an org-level decision.
        """
        if self._is_admin_permissions(user_permissions):
            return "admin_edit"

        ds_ids = [str(ds.id) for ds in (instruction.data_sources or [])]
        from app.services.folder_knowledge import instruction_folder_ids
        folder_ids = await instruction_folder_ids(db, instruction.id)
        if folder_ids:
            from app.core.permission_resolver import resolve_permissions
            rights = await resolve_permissions(db, current_user.id, organization.id)
            if not all(rights.has_resource_permission("folder", fid, "manage_instructions") for fid in folder_ids):
                return "no_permission"
            if not ds_ids and instruction.scope_mode == "targeted":
                return "agent_edit"
        if ds_ids:
            from app.core.permission_resolver import resolve_permissions
            resolved = await resolve_permissions(
                db, str(current_user.id), str(organization.id)
            )
            # Authority over a shared instruction is the INTERSECTION of its
            # agents — managing one of them is not authority over the others.
            if all(
                resolved.has_resource_permission(
                    "data_source", ds_id, "manage_instructions")
                for ds_id in ds_ids
            ):
                return "agent_edit"

        if instruction.user_id == current_user.id:
            return "owner_edit"
        return "no_permission"

    async def _handle_admin_edit(self, instruction: Instruction, instruction_data: InstructionUpdate, admin_user: User):
        """Handle admin editing any instruction (not review)"""
        
        # Admin can change status and gets credited as reviewer for status changes  
        if instruction_data.status and instruction_data.status != instruction.status:
            if instruction_data.status in ["published", "archived"]:
                instruction.reviewed_by_user_id = admin_user.id
        
        # Apply all changes (admin has full control)
        update_data = instruction_data.model_dump(exclude_unset=True, exclude={'data_source_ids', 'references'})
        for field, value in update_data.items():
            setattr(instruction, field, value)

    # Modes the product no longer has. A stored value may still contain one
    # until the backfill migration runs, and the editor strips them from the
    # draft on load (so an edit cannot write one back). That means a client can
    # legitimately send applicable_modes that differs from storage by exactly a
    # retired mode without the user having touched the control — which is not a
    # governance change and must not be refused.
    RETIRED_MODES = ('deep',)

    @classmethod
    def _normalize_for_compare(cls, field: str, value):
        """Value as it should be compared for 'did the caller change this?'."""
        if field == 'applicable_modes' and isinstance(value, list):
            return [m for m in value if m not in cls.RETIRED_MODES]
        return value

    def _apply_fields(self, instruction: Instruction,
                      instruction_data: InstructionUpdate, allowed) -> None:
        """Apply `allowed` fields, and 403 on any other field the caller sent.

        Explicitly REJECTING out-of-tier fields rather than dropping them is the
        point: a silently ignored `load_mode` looks like a successful save in the
        UI and the setting simply never changes.
        """
        payload = instruction_data.model_dump(exclude_unset=True)
        # Scope + references are enforced/applied by the caller, not here.
        for k in ('data_source_ids', 'references', 'label_ids', 'category_ids'):
            payload.pop(k, None)
        # Only refuse fields the caller is actually CHANGING. The editor
        # autosaves the whole draft on every keystroke-settle, so an unchanged
        # out-of-tier field riding along in the payload must not fail the save —
        # only a real attempt to change one should.
        refused = sorted(
            k for k, v in payload.items()
            if k not in allowed and v is not None
            and self._normalize_for_compare(k, v)
            != self._normalize_for_compare(k, getattr(instruction, k, None))
        )
        if refused:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Permission denied: editing {', '.join(refused)} on this "
                    "instruction needs manage_instructions on every agent it is "
                    "attached to (org-level for instructions attached to none)."
                ),
            )
        for field in allowed:
            if hasattr(instruction_data, field) and getattr(instruction_data, field) is not None:
                setattr(instruction, field, getattr(instruction_data, field))

    async def _handle_agent_edit(self, instruction: Instruction, instruction_data: InstructionUpdate, user: User):
        """Per-agent manager: content + governance on their own agents."""
        if instruction_data.status and instruction_data.status != instruction.status:
            if instruction_data.status in ["published", "archived"]:
                instruction.reviewed_by_user_id = user.id
        self._apply_fields(instruction, instruction_data,
                           self.CONTENT_FIELDS + self.GOVERNANCE_FIELDS)

    async def _handle_owner_edit(self, instruction: Instruction, instruction_data: InstructionUpdate):
        """Author of a scope-less instruction: content only.

        Governance on an instruction attached to no agent is org-level — it
        reaches every agent, so its load_mode/status is not the author's call.
        """
        self._apply_fields(instruction, instruction_data, self.CONTENT_FIELDS)

    @staticmethod
    def _enforce_skill_load_mode(instruction: Instruction) -> None:
        """Skills always use 'intelligent' (smart) retrieval.

        A skill is meant to be surfaced contextually (advertised in the prompt and
        pulled on demand via read_instruction), never force-loaded. Enforce this
        server-side so the load_mode can never drift to 'always'/'disabled' for a
        skill regardless of what the caller passed.
        """
        if getattr(instruction, "kind", "instruction") == "skill":
            if instruction.load_mode != "intelligent":
                instruction.load_mode = "intelligent"

    def _is_admin_permissions(self, user_permissions: set) -> bool:
        """MVP: org-level manage_instructions is the admin gate."""
        return 'manage_instructions' in user_permissions or 'full_admin_access' in user_permissions

    async def _can_auto_publish_build(
        self, db: AsyncSession, build, current_user: User, user_permissions: set,
    ) -> bool:
        """Whether a build should auto-approve + promote to main on finalize.

        Two tiers:
        - Org admins (`full_admin_access` / org-level `manage_instructions`)
          publish anything, including global instructions.
        - Agent admins (per-agent `manage`, the agent-manager tier) auto-publish
          only when EVERY instruction in the build is attached to data source(s)
          they hold `manage_instructions` on (via the `manage` grant) and NONE is
          global. Authoring an org-wide global instruction stays an org-level
          capability, so a build that touches one falls back to admin review.
        """
        # Org admin → always (covers global + any agent).
        if self._is_admin_permissions(user_permissions):
            return True
        if current_user is None:
            return False

        from app.models.build_content import BuildContent
        from app.core.permission_resolver import resolve_permissions

        # Only the instructions this build actually CHANGES matter. Builds are
        # created with copy_from_main=True, so they also carry every untouched
        # instruction in the org — judging authority over those would mean one
        # global instruction anywhere blocks every agent manager from ever
        # promoting a build (accept would 200 and silently never reach main).
        #
        # It is also what keeps this check off the critical path: unfiltered, it
        # loaded the whole workspace's instruction ids plus all their data-source
        # associations on every non-org-admin save — O(instructions in the org).
        instr_ids = [
            str(iid) for (iid,) in (await db.execute(
                select(BuildContent.instruction_id)
                .where(
                    BuildContent.build_id == str(build.id),
                    BuildContent.is_change == True,
                )
                .distinct()
            )).all()
        ]
        if not instr_ids:
            # Nothing changed → nothing to gate; let the promotion through so a
            # no-op build doesn't strand itself in pending_approval.
            return True

        # Map each instruction in the build to its attached data source ids.
        assoc = instruction_data_source_association
        rows = (await db.execute(
            select(assoc.c.instruction_id, assoc.c.data_source_id)
            .where(assoc.c.instruction_id.in_(instr_ids))
        )).all()
        ds_by_instr: dict = {}
        for iid, ds_id in rows:
            ds_by_instr.setdefault(str(iid), set()).add(str(ds_id))

        # Any global instruction (no data source) in the build → org-admin only.
        from app.models.folder import folder_instructions
        folder_rows = (await db.execute(select(folder_instructions.c.instruction_id, folder_instructions.c.folder_id,
            Instruction.scope_mode).join(Instruction, Instruction.id == folder_instructions.c.instruction_id)
            .where(folder_instructions.c.instruction_id.in_(instr_ids)))).all()
        folder_scoped = {iid for iid, _, mode in folder_rows if mode == "targeted"}
        if any(not ds_by_instr.get(iid) and iid not in folder_scoped for iid in instr_ids):
            return False

        resolved = await resolve_permissions(
            db, str(current_user.id), str(build.organization_id)
        )
        if any(not resolved.has_resource_permission("folder", fid, "manage") for _, fid, _ in folder_rows):
            return False
        all_ds = {ds for dss in ds_by_instr.values() for ds in dss}
        return all(
            resolved.has_resource_permission("data_source", ds_id, "manage_instructions")
            for ds_id in all_ds
        )

    async def _get_instruction_by_id(self, db: AsyncSession, instruction_id: str, organization: Organization) -> Instruction:
        """Get instruction by ID with proper error handling.

        Eager-loads ``data_sources``: the edit-tier decision reads them, and an
        async session can't lazy-load. It used to work only when the caller had
        already loaded the row in the same session (the REST route does; an
        MCP caller whose session was committed in between did not).
        """
        
        result = await db.execute(
            select(Instruction).options(selectinload(Instruction.data_sources)).where(
                and_(
                    Instruction.id == instruction_id,
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at == None
                )
            )
        )
        instruction = result.scalar_one_or_none()
        
        if not instruction:
            raise HTTPException(status_code=404, detail="Instruction not found")
        
        return instruction

    def _get_own_instructions_condition(self, user_id: str):
        """Simple condition for user's own instructions"""
        return Instruction.user_id == user_id

    def _get_others_instructions_condition(
        self, 
        user_id: str, 
        permissions: set, 
        include_drafts: bool, 
        include_archived: bool, 
        include_hidden: bool
    ):
        """Get condition for viewing others' instructions based on permissions.
        
        SIMPLIFIED: Visibility is controlled by the build system (whether instruction is in main build).
        We only filter by status here, not by deprecated private_status/global_status.
        """
        # Treat instructions with NULL user_id as "others" so system/AI-created drafts are visible
        base = [or_(Instruction.user_id != user_id, Instruction.user_id == None)]
        
        if 'manage_instructions' in permissions or 'full_admin_access' in permissions:
            # Admin: see everything with optional filters
            if not include_drafts:
                base.append(Instruction.status != "draft")
            if not include_archived:
                base.append(Instruction.status != "archived")
            if not include_hidden:
                base.append(Instruction.is_seen == True)
            return and_(*base)

        # Non-admin org members: only published, visible instructions.
        # Per-DS visibility is enforced at the route layer via DS resource grants.
        base.extend([
            Instruction.status == "published",
            Instruction.is_seen == True,
        ])
        return and_(*base)

    def _can_filter_by_user(self, permissions: set) -> bool:
        """Only org instruction admins may filter the list by arbitrary user id."""
        return 'manage_instructions' in permissions or 'full_admin_access' in permissions

    async def _execute_instructions_query(
        self,
        db: AsyncSession,
        organization: Organization,
        conditions: list,
        status: Optional[str],
        categories: Optional[List[str]],
        skip: int,
        limit: int,
        data_source_ids: Optional[List[str]] = None,
        source_types: Optional[List[str]] = None,
        load_modes: Optional[List[str]] = None,
        label_ids: Optional[List[str]] = None,
        search: Optional[str] = None,
        build_id: Optional[str] = None,
        include_global: bool = True,
        current_user: Optional[User] = None,
        kind: Optional[str] = None,
        global_only: bool = False,
        pending_only: bool = False,
        light: bool = False,
        live: Optional[bool] = True,
        session_scope: bool = False,
        folder_id: Optional[str] = None,
        include_unassigned: bool = False,
    ) -> dict:
        """Execute the instructions query with given conditions. Returns paginated response.

        By default, loads instructions from the main build (is_main=True).
        Pass build_id to load from a specific build instead.

        Every caller (admins included) only sees instructions that are global
        (attached to no data source) or attached to a data source they are an
        explicit member of (or that is public). Org admins do not get a blanket
        bypass here — the list mirrors the default data-sources view.
        """
        from sqlalchemy import func
        from app.models.instruction_label import InstructionLabel
        from app.models.metadata_resource import MetadataResource
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        
        # Base query conditions
        base_conditions = [
            Instruction.organization_id == organization.id,
            Instruction.deleted_at == None
        ]
        live_pending_ids_for_list: Optional[set] = None
        live_pending_candidate_ids: Optional[set] = None
        
        # Get the target build (specific or main)
        target_build_id = build_id
        if not target_build_id:
            # Get the main build for this organization
            target_build_id = await resolve_main_build_id(db, str(organization.id))
        
        # If we have a target build, filter instructions to only those in the build
        if target_build_id:
            # Get instruction IDs that are in the target build
            build_instruction_ids_subquery = (
                select(BuildContent.instruction_id)
                .where(BuildContent.build_id == target_build_id)
            )
            # `live=False` inverts the whole membership rule: instructions the
            # org still holds that the live build does NOT carry, so the agent
            # isn't using them. Without this they are unreachable through the
            # API — the list has always been "what's in the live build", which
            # is exactly why a set of instructions could silently stop being
            # used with no view that could show it.
            if live is False:
                base_conditions.append(~Instruction.id.in_(build_instruction_ids_subquery))
                target_build_id = None  # membership handled; skip the pending merge
            elif live is None:
                target_build_id = None  # no membership filter at all
        if target_build_id:
            membership_clause = Instruction.id.in_(build_instruction_ids_subquery)
            # For the default main-build list (the /agents tree), also surface
            # instructions awaiting approval that aren't in main yet — e.g. a new
            # instruction a non-admin proposed, or a not-yet-approved edit. They
            # come back flagged via current_build_status (set below) so the tree
            # can render them highlighted as "Pending review". Skip when an
            # explicit build_id is requested (that caller wants exactly that build).
            if build_id is None and current_user is not None:
                # The pending merge only needs to surface pending rows THIS list
                # would actually show. When scoped to specific agents (or the
                # global group), restrict the CPU-heavy per-hunk sweep to that
                # subset instead of the whole org — output-identical (the
                # data_source_ids / global_only filters below already exclude
                # everything else) but bounded by the page, not the org. Without
                # this, expanding one agent recomputes every pending change in the
                # org (seconds at thousands of pending).
                pending_candidates: Optional[List[str]] = None
                if data_source_ids:
                    pending_candidates = [
                        str(r[0]) for r in (await db.execute(
                            select(instruction_data_source_association.c.instruction_id)
                            .where(instruction_data_source_association.c.data_source_id.in_(data_source_ids))
                        )).all()
                    ]
                elif global_only:
                    pending_candidates = [
                        str(r[0]) for r in (await db.execute(
                            select(Instruction.id).where(and_(
                                Instruction.organization_id == organization.id,
                                (~Instruction.data_sources.any() & (Instruction.scope_mode == "global")),
                            ))
                        )).all()
                    ]
                pending_ids = await self.get_pending_change_instruction_ids(
                    db, organization, current_user, candidate_ids=pending_candidates,
                    verify=False,  # equality fast paths; drifted rows still verify
                )
                live_pending_ids_for_list = {str(i) for i in pending_ids}
                live_pending_candidate_ids = (
                    set(pending_candidates) if pending_candidates is not None else None
                )
                if pending_ids:
                    membership_clause = or_(
                        membership_clause,
                        Instruction.id.in_([str(i) for i in pending_ids]),
                    )
            base_conditions.append(membership_clause)

        # Per-data-source visibility — applied to EVERYONE, admins included.
        # An instruction tied to a data source (agent) is only visible to users
        # who can actually access that data source; global instructions (no data
        # source) stay visible to all. This mirrors the default data-sources
        # list (see data_source_service.get_data_sources): the view is scoped to
        # *explicit* membership/grants even for admins — being an org admin does
        # not flood the table with instructions for agents you never joined. (An
        # admin retains capability bypass elsewhere and can still open any
        # instruction directly; this only governs the list.) Public data sources
        # are visible to every member.
        if current_user is not None:
            from app.core.permission_resolver import get_member_data_source_ids
            member_ds_ids = await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
            public_ds_subquery = (
                select(DataSource.id).where(
                    and_(
                        DataSource.organization_id == organization.id,
                        DataSource.is_public == True,
                    )
                )
            )
            from app.services.folder_knowledge import visible_instruction_folders
            visible_ds_clauses = [
                await visible_instruction_folders(db, organization, current_user),
                Instruction.data_sources.any(DataSource.id.in_(public_ds_subquery))
            ]
            if member_ds_ids:
                visible_ds_clauses.append(
                    Instruction.data_sources.any(DataSource.id.in_(member_ds_ids))
                )
            if include_unassigned and await can_see_unassigned(db, current_user, organization):
                visible_ds_clauses.append(unassigned_targeted_clause())
            base_conditions.append(
                or_(
                    (~Instruction.data_sources.any() & (Instruction.scope_mode == "global")),  # global instruction
                    *visible_ds_clauses,
                )
            )

        # Build filter conditions list
        filter_conditions = []
        
        if status:
            filter_conditions.append(Instruction.status == status)
        if kind:
            filter_conditions.append(Instruction.kind == kind)
        if global_only:
            # Lazy "Global instructions" group: instructions attached to no agent.
            # Skills are global too, but the tree lists them under their own
            # "Skills" group — including them here would show every skill twice.
            filter_conditions.append((~Instruction.data_sources.any() & (Instruction.scope_mode == "global")))
            filter_conditions.append(
                or_(Instruction.kind.is_(None), Instruction.kind != "skill")
            )
        if pending_only:
            # "Pending changes" view: only instructions with a LIVE pending change.
            # The set is computed by the shared, access-scoped helper (same rule as
            # /instructions/pending-changes and the per-instruction review), so this
            # never widens visibility beyond the base_conditions above. Scope the
            # (CPU-heavy) sweep to the requested agents/global subset when present.
            pending_candidates: Optional[List[str]] = None
            if data_source_ids:
                pending_candidates = [
                    str(r[0]) for r in (await db.execute(
                        select(instruction_data_source_association.c.instruction_id)
                        .where(instruction_data_source_association.c.data_source_id.in_(data_source_ids))
                    )).all()
                ]
            elif global_only:
                pending_candidates = [
                    str(r[0]) for r in (await db.execute(
                        select(Instruction.id).where(and_(
                            Instruction.organization_id == organization.id,
                            (~Instruction.data_sources.any() & (Instruction.scope_mode == "global")),
                        ))
                    )).all()
                ]
            pending_candidate_ids = (
                set(pending_candidates) if pending_candidates is not None else None
            )
            if current_user is None:
                pending_ids = set()
            elif (
                live_pending_ids_for_list is not None
                and (
                    live_pending_candidate_ids is None
                    or pending_candidate_ids == live_pending_candidate_ids
                )
            ):
                pending_ids = live_pending_ids_for_list
            else:
                pending_ids = await self.get_pending_change_instruction_ids(
                    db, organization, current_user, candidate_ids=pending_candidates,
                    verify=False,
                )
                live_pending_ids_for_list = {str(i) for i in pending_ids}
                live_pending_candidate_ids = pending_candidate_ids
            filter_conditions.append(
                Instruction.id.in_([str(i) for i in pending_ids]) if pending_ids
                else literal(False)
            )
        if categories:
            filter_conditions.append(Instruction.category.in_(categories))
        if session_scope:
            from app.services.folder_knowledge import instruction_scope
            filter_conditions.append(instruction_scope(data_source_ids or [], folder_id))
        elif data_source_ids:
            # Filter by any of the specified domain IDs (OR logic)
            if include_global:
                # Include instructions that match the data sources OR have no data sources (global)
                filter_conditions.append(
                    or_(
                        Instruction.data_sources.any(DataSource.id.in_(data_source_ids)),
                        (~Instruction.data_sources.any() & (Instruction.scope_mode == "global"))  # No data sources = global
                    )
                )
            else:
                filter_conditions.append(Instruction.data_sources.any(DataSource.id.in_(data_source_ids)))
        if source_types:
            # Build source type filter conditions
            # source_types can contain: 'user', 'ai', 'git', 'dbt', 'markdown', etc.
            # Supports both new flow (structured_data->>'resource_type') and legacy (MetadataResource)
            source_type_conditions = []
            for st in source_types:
                if st == 'user':
                    source_type_conditions.append(Instruction.source_type == 'user')
                elif st == 'ai':
                    source_type_conditions.append(Instruction.source_type == 'ai')
                elif st == 'git':
                    # All git-sourced instructions (dbt, markdown, etc.)
                    source_type_conditions.append(Instruction.source_type == 'git')
                elif st == 'dbt':
                    # Git instructions with dbt resource types (dbt_model, dbt_source, etc.)
                    source_type_conditions.append(
                        and_(
                            Instruction.source_type == 'git',
                            or_(
                                Instruction.structured_data['resource_type'].as_string().like('dbt_%'),
                                Instruction.source_metadata_resource.has(
                                    MetadataResource.resource_type.like('dbt_%')
                                ),
                            )
                        )
                    )
                elif st == 'markdown':
                    # Git instructions with markdown resource type
                    source_type_conditions.append(
                        and_(
                            Instruction.source_type == 'git',
                            or_(
                                Instruction.structured_data['resource_type'].as_string() == 'markdown_document',
                                Instruction.source_metadata_resource.has(
                                    MetadataResource.resource_type == 'markdown_document'
                                ),
                            )
                        )
                    )
            if source_type_conditions:
                filter_conditions.append(or_(*source_type_conditions))
        if load_modes:
            filter_conditions.append(Instruction.load_mode.in_(load_modes))
        if label_ids:
            filter_conditions.append(Instruction.labels.any(InstructionLabel.id.in_(label_ids)))
        if search:
            search_term = f"%{search.lower()}%"
            filter_conditions.append(
                or_(
                    func.lower(Instruction.text).like(search_term),
                    func.lower(Instruction.title).like(search_term)
                )
            )
        
        # Build the main query. lazyload("*") suppresses DataSource's
        # lazy="selectin" cascade (reports → widgets/queries/completions/…)
        # that would otherwise fire per loaded Instruction.data_sources.
        # The list response uses DataSourceMinimalSchema (id/name/description
        # only), so DS sub-relationships are pure waste.
        # The light projection carries only user_id, so the author/reviewer rows
        # it would otherwise selectin-load per page are skipped entirely.
        eager = [
            selectinload(Instruction.data_sources).options(lazyload("*")),
            selectinload(Instruction.labels),
        ]
        if not light:
            eager += [selectinload(Instruction.user), selectinload(Instruction.reviewed_by)]
        query = (
            select(Instruction)
            .options(*eager)
            .where(and_(*base_conditions))
        )
        
        # Apply permission-based conditions
        if conditions:
            query = query.where(or_(*conditions))
        else:
            query = query.where(False)  # No access
        
        # Apply filter conditions
        for fc in filter_conditions:
            query = query.where(fc)
        
        # Count total before pagination
        count_query = select(func.count()).select_from(query.subquery())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        # Apply pagination and ordering
        query = query.offset(skip).limit(limit).order_by(Instruction.created_at.desc())
        
        result = await db.execute(query)
        instructions = result.scalars().all()
        
        # Map to list schema
        from app.schemas.instruction_schema import (
            InstructionListItemSchema,
            InstructionListSchema,
            build_preview,
        )
        from app.schemas.data_source_schema import DataSourceMinimalSchema
        from app.schemas.instruction_label_schema import InstructionLabelSchema

        # Table references for the light projection. The tree groups an agent's
        # instructions under the tables they reference, so a row that carries no
        # reference at all cannot be filed — every table node read as empty once
        # the tree moved to this projection. Only the referenced table ids are
        # needed for that (a handful of uuids), not the reference rows, so this
        # stays a single flat SELECT rather than a relationship hydration.
        table_ref_ids: Dict[str, List[str]] = {}
        if light and instructions:
            from app.models.instruction_reference import InstructionReference
            ref_rows = await db.execute(
                select(
                    InstructionReference.instruction_id,
                    InstructionReference.object_id,
                )
                .where(
                    and_(
                        InstructionReference.instruction_id.in_(
                            [str(i.id) for i in instructions]
                        ),
                        InstructionReference.object_type == "datasource_table",
                    )
                )
            )
            for ref_instruction_id, object_id in ref_rows.all():
                bucket = table_ref_ids.setdefault(str(ref_instruction_id), [])
                if str(object_id) not in bucket:
                    bucket.append(str(object_id))

        # Folder placements for every row (light + full): the pending/review
        # grouping files a folder-scoped instruction (no agents) under its folder,
        # not the global bucket — it needs the folder each row lives in. One flat
        # SELECT keyed by instruction id, never N+1.
        folder_map: Dict[str, List[dict]] = {}
        if instructions:
            from app.models.folder import folder_instructions, Folder
            fi_rows = await db.execute(
                select(folder_instructions.c.instruction_id, Folder.id, Folder.name)
                .join(Folder, Folder.id == folder_instructions.c.folder_id)
                .where(
                    folder_instructions.c.instruction_id.in_([str(i.id) for i in instructions]),
                    Folder.deleted_at.is_(None),
                )
            )
            rows = fi_rows.all()
            if current_user is not None and rows:
                # Same folders the detail view shows: only those the caller may browse.
                from app.core.permission_resolver import resolve_permissions
                rights = await resolve_permissions(db, str(current_user.id), str(organization.id))
                rows = [r for r in rows if rights.has_resource_permission("folder", str(r[1]), "browse")]
            for iid, fid, fname in rows:
                folder_map.setdefault(str(iid), []).append({"id": str(fid), "name": fname})

        list_items: List = []
        for inst in instructions:
            ds_min = [DataSourceMinimalSchema.from_orm(ds) for ds in (inst.data_sources or [])]
            if light:
                # Light projection: no body, no nested user records. See
                # InstructionListItemSchema for why (81% of the full row is the
                # instruction body repeated three ways).
                list_items.append(
                    InstructionListItemSchema(
                        scope_mode=inst.scope_mode,
                        folders=folder_map.get(str(inst.id), []),
                        id=str(inst.id),
                        title=getattr(inst, "title", None),
                        preview=build_preview(inst.text),
                        description=getattr(inst, "description", None),
                        status=inst.status,
                        category=inst.category,
                        kind=getattr(inst, "kind", "instruction") or "instruction",
                        load_mode=getattr(inst, "load_mode", "always") or "always",
                        source_type=getattr(inst, "source_type", "user") or "user",
                        source_file_path=getattr(inst, "source_file_path", None),
                        source_sync_enabled=(
                            getattr(inst, "source_sync_enabled", True)
                            if getattr(inst, "source_sync_enabled", None) is not None else True
                        ),
                        user_id=inst.user_id,
                        is_seen=inst.is_seen,
                        can_user_toggle=inst.can_user_toggle,
                        ai_source=getattr(inst, "ai_source", None),
                        applicable_modes=getattr(inst, "applicable_modes", None),
                        applicable_channels=getattr(inst, "applicable_channels", None),
                        catalog_key=getattr(inst, "catalog_key", None),
                        catalog_version=getattr(inst, "catalog_version", None),
                        current_version_id=getattr(inst, "current_version_id", None),
                        table_ref_ids=table_ref_ids.get(str(inst.id), []),
                        data_sources=ds_min,
                        labels=[InstructionLabelSchema.from_orm(l) for l in (inst.labels or [])],
                        created_at=inst.created_at,
                        updated_at=inst.updated_at,
                    )
                )
                continue
            list_items.append(
                InstructionListSchema(
                    scope_mode=inst.scope_mode,
                    folders=folder_map.get(str(inst.id), []),
                    id=str(inst.id),
                    text=inst.text,
                    status=inst.status,
                    category=inst.category,
                    user_id=inst.user_id,
                    user=UserSchema.from_orm(inst.user) if inst.user else None,
                    organization_id=inst.organization_id,
                    private_status=inst.private_status,
                    global_status=inst.global_status,
                    is_seen=inst.is_seen,
                    can_user_toggle=inst.can_user_toggle,
                    reviewed_by_user_id=inst.reviewed_by_user_id,
                    reviewed_by=UserSchema.from_orm(inst.reviewed_by) if inst.reviewed_by else None,
                    data_sources=ds_min,
                    labels=[InstructionLabelSchema.from_orm(label) for label in (inst.labels or [])],
                    created_at=inst.created_at,
                    updated_at=inst.updated_at,
                    ai_source=getattr(inst, "ai_source", None),
                    # Unified Instructions System fields
                    source_type=getattr(inst, "source_type", "user") or "user",
                    source_metadata_resource_id=getattr(inst, "source_metadata_resource_id", None),
                    source_file_path=getattr(inst, "source_file_path", None),
                    source_git_commit_sha=getattr(inst, "source_git_commit_sha", None),
                    source_sync_enabled=getattr(inst, "source_sync_enabled", True) if getattr(inst, "source_sync_enabled", None) is not None else True,
                    load_mode=getattr(inst, "load_mode", "always") or "always",
                    applicable_modes=getattr(inst, "applicable_modes", None),
                    applicable_channels=getattr(inst, "applicable_channels", None),
                    kind=getattr(inst, "kind", "instruction") or "instruction",
                    title=getattr(inst, "title", None),
                    # Declared on the schema but never populated here, so every
                    # full list row reported description=None — which for a
                    # skill is the one line that says what it is for.
                    description=getattr(inst, "description", None),
                    catalog_key=getattr(inst, "catalog_key", None),
                    catalog_version=getattr(inst, "catalog_version", None),
                    structured_data=getattr(inst, "structured_data", None),
                    formatted_content=getattr(inst, "formatted_content", None),
                    # Build System fields
                    current_version_id=getattr(inst, "current_version_id", None),
                )
            )
        
        # Batch-populate current_build_{id,status} so the list can show a
        # "Pending review" status. A build snapshots the whole instruction set,
        # so mere membership in a non-main draft/pending build is NOT a real
        # change — mirror GET /instructions/{id}/pending-builds and only count
        # builds whose instruction version DIFFERS from the main build's version
        # (or where the instruction isn't in main at all, i.e. created in a draft).
        if list_items:
            try:
                from app.models.instruction_build import InstructionBuild
                from app.models.build_content import BuildContent
                inst_ids = [it.id for it in list_items]
                # main build version per instruction
                main_rows = await db.execute(
                    select(BuildContent.instruction_id, BuildContent.instruction_version_id)
                    .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
                    .where(
                        BuildContent.instruction_id.in_(inst_ids),
                        InstructionBuild.organization_id == str(organization.id),
                        InstructionBuild.is_main == True,  # noqa: E712
                        InstructionBuild.deleted_at == None,  # noqa: E711
                        BuildContent.deleted_at == None,  # noqa: E711
                    )
                )
                main_ver: dict = {str(iid): vid for iid, vid in main_rows.all()}
                # non-main draft/pending builds, newest first. Pull build
                # provenance (source / creator / created_at) in the same pass so
                # the "Pending changes" view can show who+when without a per-row
                # round-trip.
                from app.models.user import User as _User
                build_rows = await db.execute(
                    select(
                        BuildContent.instruction_id,
                        InstructionBuild.id,
                        InstructionBuild.status,
                        BuildContent.instruction_version_id,
                        InstructionBuild.source,
                        InstructionBuild.created_at,
                        _User.name,
                        _User.email,
                    )
                    .join(InstructionBuild, BuildContent.build_id == InstructionBuild.id)
                    .outerjoin(_User, _User.id == InstructionBuild.created_by_user_id)
                    .where(
                        BuildContent.instruction_id.in_(inst_ids),
                        InstructionBuild.organization_id == str(organization.id),
                        InstructionBuild.is_main == False,  # noqa: E712
                        InstructionBuild.status.in_(['draft', 'pending_approval']),
                        InstructionBuild.deleted_at == None,  # noqa: E711
                        BuildContent.deleted_at == None,  # noqa: E711
                        # Carry-over rows can't be the reason a row reads as
                        # pending: the authoritative gate below
                        # (get_pending_change_instruction_ids) gates on the same
                        # flag, so a row that matches its base is dropped there
                        # anyway. Filtering here keeps this from scanning every
                        # draft build's full snapshot of the on-screen rows —
                        # and makes the build attributed to an instruction the
                        # build that actually changed it.
                        BuildContent.is_change.is_(True),
                    )
                    .order_by(InstructionBuild.created_at.desc())
                )
                latest_by_inst: dict = {}
                pending_meta_by_inst: dict = {}
                for inst_id, b_id, b_status, ver_id, b_source, b_created_at, u_name, u_email in build_rows.all():
                    key = str(inst_id)
                    mv = main_ver.get(key)
                    if mv is not None and ver_id == mv:
                        continue  # inherited the main version — not a real pending change
                    if key not in latest_by_inst:  # rows are newest-first
                        latest_by_inst[key] = (str(b_id), b_status)
                        pending_meta_by_inst[key] = {
                            "source": b_source,
                            "created_by": (u_name or u_email),
                            "created_at": b_created_at,
                        }
                # Gate on the authoritative pending set (same rule as
                # /instructions/pending-changes and the single-instruction
                # detail). A build whose version differs from main but whose
                # change is already applied/covered has no LIVE review hunk and
                # must NOT read as "Pending review" here when it reads "Active"
                # everywhere else.
                if latest_by_inst and current_user is not None:
                    latest_ids = {str(iid) for iid in latest_by_inst.keys()}
                    if (
                        live_pending_ids_for_list is not None
                        and (
                            live_pending_candidate_ids is None
                            or latest_ids.issubset(live_pending_candidate_ids)
                        )
                    ):
                        pending_ids = {
                            iid for iid in latest_ids
                            if iid in live_pending_ids_for_list
                        }
                    else:
                        pending_ids = await self.get_pending_change_instruction_ids(
                            db, organization, current_user,
                            candidate_ids=list(latest_by_inst.keys()),
                            verify=False,
                        )
                else:
                    pending_ids = set()
                for it in list_items:
                    hit = latest_by_inst.get(str(it.id))
                    if hit and str(it.id) in pending_ids:
                        it.current_build_id, it.current_build_status = hit
                        meta = pending_meta_by_inst.get(str(it.id)) or {}
                        it.pending_source = meta.get("source")
                        it.pending_created_by = meta.get("created_by")
                        it.pending_created_at = meta.get("created_at")
            except Exception as e:
                logger.warning(f"Failed to batch-resolve current builds for instruction list: {e}")

        # Post-filter by per-user table accessibility (user_data_source_tables overlay).
        # Excludes instructions whose table references are ALL inaccessible to the user.
        if current_user:
            list_items = await self._filter_list_items_by_table_accessibility(
                db, list_items, str(current_user.id)
            )

        return {
            "items": list_items,
            "total": total,
            "page": (skip // limit) + 1 if limit > 0 else 1,
            "per_page": limit,
            "pages": (total + limit - 1) // limit if limit > 0 else 1
        }

    async def export_agent_bundle_zip(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        data_source_id: str,
    ) -> tuple[bytes, str]:
        """Serialize one agent to a portable zip bundle. Returns ``(zip_bytes,
        agent_name)``. Layout::

            instructions/*.md   one file per live instruction, YAML frontmatter
            agent.yaml          the agent manifest (config, tables, tools, members)
            evals/*.yaml        one file per test suite scoped to this agent
            queries/*.yaml      one file per saved query (Entity) scoped to this agent

        Each instruction's frontmatter carries the metadata that
        ``instruction_sync_service`` reads back (title, category, status,
        load_mode, kind, references), so the markdown round-trips into a git repo
        the agent can re-sync. ``agent.yaml`` / ``evals/*.yaml`` reuse the same
        serializers as ``GET /agents/{name}.yaml`` and
        ``GET /tests/suites/{id}/export``.

        Authorization is enforced at the route layer (per-agent ``manage``, which
        implies ``manage_instructions`` and ``manage_evals``); this method assumes
        the caller may manage the agent. Instructions still run through
        ``get_instructions`` so the same visibility rules as the list apply. The
        agent.yaml and evals sections are best-effort: a failure in either is
        logged and skipped rather than failing the whole download.
        """
        import io
        import zipfile
        import yaml

        ds = (await db.execute(
            select(DataSource).where(and_(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id,
            ))
        )).scalar_one_or_none()
        if ds is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        agent_name = getattr(ds, "name", None) or "agent"

        # Live instructions the main build carries for this agent — what the list
        # shows. Global (agent-less) instructions are intentionally excluded:
        # export is per-agent. Paged rather than one capped call, so an agent
        # with more instructions than any single page can't silently export a
        # partial archive (a truncated backup reads as a complete one).
        # include_drafts / include_archived mirror the flags the /agents tree
        # sends when it lists an agent's instructions (KnowledgeExplorer.loadGroup)
        # and the flags its badge count uses (get_instruction_counts). Without
        # them the bundle silently drops draft/archived instructions the user sees
        # in the UI, so the download count came up short of the badge (the "106 in
        # the agent, 103 in the zip" report).
        items = []
        page_size = 500
        skip = 0
        while True:
            result = await self.get_instructions(
                db, organization, current_user,
                skip=skip, limit=page_size,
                data_source_ids=[data_source_id],
                include_global=False,
                include_own=True,
                include_drafts=True,
                include_archived=True,
                live=True,
            )
            batch = result.get("items", [])
            items.extend(batch)
            skip += page_size
            # Continue while the SQL-level total says more pages exist. A short
            # page alone is NOT a stop signal: the per-user table-accessibility
            # post-filter trims pages after SQL pagination, so a mid-list page
            # can come back short while rows remain beyond it.
            if skip >= int(result.get("total") or 0):
                break

        # Resolve references (table / metadata-resource / memory scopes) for the
        # visible instructions in one query, so a table- or tool-scoped rule
        # carries that scope in its exported frontmatter. display_text is the
        # human label shown in the UI; fall back to type:id when it's absent.
        from app.models.instruction_reference import InstructionReference
        refs_by_instruction: dict = {}
        inst_ids = [str(it.id) for it in items]
        if inst_ids:
            ref_rows = (await db.execute(
                select(
                    InstructionReference.instruction_id,
                    InstructionReference.object_type,
                    InstructionReference.object_id,
                    InstructionReference.display_text,
                ).where(InstructionReference.instruction_id.in_(inst_ids))
            )).all()
            for iid, otype, oid, dtext in ref_rows:
                label = dtext or f"{otype}:{oid}"
                refs_by_instruction.setdefault(str(iid), []).append(label)

        # Folder layout: recreate the agent's instruction directories so each
        # markdown file lands in the same folder it sits in under the agent
        # (InstructionDirectory + its placements), instead of a flat dump. Only
        # this agent's scope is considered — an instruction shared with another
        # agent keeps whatever folder it has HERE. No placement => repo root.
        from app.models.instruction_directory import (
            InstructionDirectory,
            InstructionDirectoryPlacement,
        )
        dir_by_id: dict = {}
        for did, dname, dparent in (await db.execute(
            select(
                InstructionDirectory.id,
                InstructionDirectory.name,
                InstructionDirectory.parent_id,
            ).where(InstructionDirectory.data_source_id == data_source_id)
        )).all():
            dir_by_id[str(did)] = (dname, str(dparent) if dparent else None)
        dir_for_instruction: dict = {}
        if inst_ids and dir_by_id:
            for iid, did in (await db.execute(
                select(
                    InstructionDirectoryPlacement.instruction_id,
                    InstructionDirectoryPlacement.directory_id,
                ).where(InstructionDirectoryPlacement.instruction_id.in_(inst_ids))
            )).all():
                # Keep only placements in THIS agent's directory scope.
                if str(did) in dir_by_id:
                    dir_for_instruction[str(iid)] = str(did)

        def _slug(value: str) -> str:
            value = re.sub(r"[^\w\s-]", "", value or "").strip().replace(" ", "-").lower()
            return value

        def _dir_path(directory_id: str) -> str:
            """Slash-joined slug path from the scope root to this directory,
            walking parent_id. Guards against a cycle in the parent chain."""
            parts: list[str] = []
            seen: set[str] = set()
            cur = directory_id
            while cur and cur in dir_by_id and cur not in seen:
                seen.add(cur)
                dname, dparent = dir_by_id[cur]
                parts.append(_slug(dname) or "folder")
                cur = dparent
            return "/".join(reversed(parts))

        buf = io.BytesIO()
        used_names: set[str] = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for it in items:
                # Prefer the git source path (already unique + meaningful), else a
                # slug of the title, else the id — always ending in .md.
                base = None
                if getattr(it, "source_file_path", None):
                    base = it.source_file_path.rsplit("/", 1)[-1]
                    if not base.endswith(".md"):
                        base = f"{base}.md"
                if not base:
                    base = f"{_slug(it.title) or str(it.id)}.md"

                # Prefix the agent-folder path so the file nests where it sits in
                # the UI; de-dup within that folder, not across the whole archive.
                folder = ""
                did = dir_for_instruction.get(str(it.id))
                if did:
                    folder = _dir_path(did)
                prefix = f"instructions/{folder}/" if folder else "instructions/"

                name = f"{prefix}{base}"
                n = 1
                while name in used_names:
                    stem = base[:-3] if base.endswith(".md") else base
                    name = f"{prefix}{stem}-{n}.md"
                    n += 1
                used_names.add(name)

                # Frontmatter: only meaningful keys, in a stable order.
                fm: dict = {}
                if getattr(it, "title", None):
                    fm["title"] = it.title
                fm["category"] = getattr(it, "category", None) or "general"
                fm["status"] = getattr(it, "status", None) or "published"
                fm["load_mode"] = getattr(it, "load_mode", None) or "always"
                if getattr(it, "kind", None) and it.kind != "instruction":
                    fm["kind"] = it.kind
                refs = refs_by_instruction.get(str(it.id))
                if refs:
                    fm["references"] = refs

                front = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
                body = it.text or ""
                content = f"---\n{front}\n---\n\n{body}\n"
                zf.writestr(name, content)

            # agent.yaml — the full agent manifest (same serializer as
            # GET /agents/{name}.yaml). Best-effort: skip on any failure.
            try:
                from app.services.agent_yaml_service import AgentYamlService
                agent_yaml = await AgentYamlService().export(
                    db, organization, current_user, ds.name
                )
                zf.writestr("agent.yaml", agent_yaml)
            except Exception as e:
                logger.warning(f"Skipping agent.yaml in export for {data_source_id}: {e}")

            # evals/*.yaml — one file per test suite scoped to this agent (same
            # serializer as GET /tests/suites/{id}/export). Best-effort per suite.
            try:
                from app.services.test_suite_service import TestSuiteService
                suite_service = TestSuiteService()
                # Page through the agent's suites — a single capped call would
                # silently drop suites past the cap.
                suites = []
                page = 1
                while True:
                    batch = await suite_service.list_suites(
                        db, str(organization.id), current_user,
                        page=page, limit=100, data_source_id=data_source_id,
                    )
                    suites.extend(batch)
                    if len(batch) < 100:
                        break
                    page += 1
                used_suite_names: set[str] = set()
                for suite in suites:
                    try:
                        suite_yaml = await suite_service.export_yaml(
                            db, str(organization.id), current_user, str(suite.id)
                        )
                    except Exception as e:
                        logger.warning(f"Skipping eval suite {suite.id} in export: {e}")
                        continue
                    base = f"{_slug(getattr(suite, 'name', '')) or str(suite.id)}.yaml"
                    sname = base
                    k = 1
                    while sname in used_suite_names:
                        sname = f"{base[:-5]}-{k}.yaml"
                        k += 1
                    used_suite_names.add(sname)
                    zf.writestr(f"evals/{sname}", suite_yaml)
            except Exception as e:
                logger.warning(f"Skipping evals in export for {data_source_id}: {e}")

            # queries/*.yaml — one file per saved query (Entity) scoped to this
            # agent. The whole bundle round-trips through POST /agents/import
            # (AgentBundleImportService). Visibility matches the agent's "Queries" panel: EntityService
            # .list_entities applies the same bow/accessibility/workshop scoping,
            # so a viewer gets live queries plus their own drafts/suggestions —
            # the "like instructions" rule. Best-effort: skip on any failure.
            try:
                from app.services.entity_service import EntityService
                entity_service = EntityService()
                entities = []
                e_skip = 0
                e_page = 500
                while True:
                    batch = await entity_service.list_entities(
                        db, organization, current_user,
                        data_source_ids=[data_source_id],
                        skip=e_skip, limit=e_page,
                    )
                    entities.extend(batch)
                    # list_entities filters entirely in SQL before LIMIT, so a
                    # short page is a reliable end-of-list signal.
                    if len(batch) < e_page:
                        break
                    e_skip += e_page
                used_query_names: set[str] = set()
                for ent in entities:
                    q_doc: dict = {
                        "title": getattr(ent, "title", None) or "",
                        "slug": getattr(ent, "slug", None) or str(ent.id),
                        "type": getattr(ent, "type", None) or "model",
                        "status": getattr(ent, "status", None) or "draft",
                    }
                    if getattr(ent, "description", None):
                        q_doc["description"] = ent.description
                    if getattr(ent, "tags", None):
                        q_doc["tags"] = list(ent.tags)
                    if getattr(ent, "parameters", None):
                        q_doc["parameters"] = ent.parameters
                    q_doc["code"] = getattr(ent, "code", None) or ""
                    query_yaml = yaml.safe_dump(
                        q_doc, sort_keys=False, allow_unicode=True
                    )
                    # Name the file after the readable title (like instructions).
                    # The slug is often an auto-generated step-<hash> for queries
                    # promoted from a conversation, so it makes a cryptic filename;
                    # fall back to slug, then id, only when there is no title.
                    base = (
                        f"{_slug(q_doc['title']) or _slug(q_doc['slug']) or str(ent.id)}"
                        ".yaml"
                    )
                    qname = base
                    k = 1
                    while qname in used_query_names:
                        qname = f"{base[:-5]}-{k}.yaml"
                        k += 1
                    used_query_names.add(qname)
                    zf.writestr(f"queries/{qname}", query_yaml)
            except Exception as e:
                logger.warning(f"Skipping queries in export for {data_source_id}: {e}")

        return buf.getvalue(), agent_name

    async def _table_inaccessible_instruction_ids(
        self,
        db: AsyncSession,
        instruction_ids: List[str],
        user_id: str,
    ) -> set:
        """Subset of ``instruction_ids`` that are HIDDEN from the user because
        every datasource_table reference they carry is in the user's per-user
        inaccessible-table overlay (``UserDataSourceTable.is_accessible == False``).

        This is the single source of truth for the table-accessibility cut so the
        list (``_filter_list_items_by_table_accessibility``) and the /agents tree
        badges (``get_instruction_counts``) agree — otherwise a badge counts an
        instruction the lazy list then drops, producing the 3→0 flicker.

        Rules (an instruction is hidden iff ALL its table refs are inaccessible):
        - No table references → not hidden (global / text-only instruction)
        - At least one referenced table accessible → not hidden
        - No inaccessible overlay rows for the user → nothing hidden
        """
        from app.models.user_data_source_overlay import UserDataSourceTable
        from app.models.instruction_reference import InstructionReference

        ids = [str(i) for i in instruction_ids]
        if not ids:
            return set()

        # Get the set of table IDs this user cannot access
        result = await db.execute(
            select(UserDataSourceTable.data_source_table_id)
            .where(
                UserDataSourceTable.user_id == user_id,
                UserDataSourceTable.is_accessible == False,
                UserDataSourceTable.data_source_table_id.isnot(None),
            )
        )
        inaccessible = {row[0] for row in result.all()}
        if not inaccessible:
            return set()

        ref_result = await db.execute(
            select(InstructionReference.instruction_id, InstructionReference.object_id)
            .where(
                InstructionReference.instruction_id.in_(ids),
                InstructionReference.object_type == "datasource_table",
            )
        )
        refs_by_instruction: dict[str, set[str]] = {}
        for inst_id, table_id in ref_result.all():
            refs_by_instruction.setdefault(str(inst_id), set()).add(table_id)

        hidden: set = set()
        for inst_id, table_refs in refs_by_instruction.items():
            # All refs inaccessible (and there is at least one ref) → hidden.
            if table_refs and not (table_refs - inaccessible):
                hidden.add(inst_id)
        return hidden

    async def _filter_list_items_by_table_accessibility(
        self,
        db: AsyncSession,
        items: List,
        user_id: str,
    ) -> List:
        """Remove list items whose table references are all inaccessible to the user.

        Rules:
        - No table references → keep (global / text-only instruction)
        - All referenced tables inaccessible → exclude
        - At least one referenced table accessible → keep
        - No overlay rows for user → keep all (no filtering)
        """
        if not items:
            return items
        hidden = await self._table_inaccessible_instruction_ids(
            db, [str(item.id) for item in items], user_id
        )
        if not hidden:
            return items
        return [item for item in items if str(item.id) not in hidden]

    async def _get_user_permissions(self, db: AsyncSession, user: User, organization: Organization) -> set:
        """Get user's org-level permissions via the RBAC resolver."""
        from app.core.permission_resolver import resolve_permissions

        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        return set(resolved.org_permissions)

    async def get_available_references(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        q: Optional[str] = None,
        types: Optional[str] = None,
        data_source_ids: Optional[str] = None,
    ) -> List[dict]:
        """Get available reference objects that user has access to - optimized version"""
        from sqlalchemy import union_all, literal
        
        wanted = set((types or "metadata_resource,datasource_table").split(","))
        items: List[dict] = []
        
        # Parse data_source_ids parameter if provided
        target_data_source_ids = None
        if data_source_ids:
            target_data_source_ids = [ds_id.strip() for ds_id in data_source_ids.split(",") if ds_id.strip()]
        
        # Build data source access subquery once
        from app.core.permission_resolver import get_accessible_data_source_ids
        _is_admin, _accessible_ids = await get_accessible_data_source_ids(
            db, str(current_user.id), str(organization.id)
        )
        if _is_admin:
            data_source_access_subquery = (
                select(DataSource.id).filter(DataSource.organization_id == organization.id)
            )
        else:
            _clauses = [DataSource.is_public == True]
            if _accessible_ids:
                _clauses.append(DataSource.id.in_(_accessible_ids))
            data_source_access_subquery = (
                select(DataSource.id)
                .filter(DataSource.organization_id == organization.id)
                .filter(or_(*_clauses))
            )
        
        # Apply data source filtering to subquery
        if target_data_source_ids:
            data_source_access_subquery = data_source_access_subquery.filter(
                DataSource.id.in_(target_data_source_ids)
            )
        
        queries_to_union = []
        
        # Metadata Resources query with data source info
        from app.models.connection import Connection
        from app.models.domain_connection import domain_connection
        
        if "metadata_resource" in wanted:
            mr_query = (
                select(
                    MetadataResource.id.label('id'),
                    literal('metadata_resource').label('type'),
                    MetadataResource.name.label('name'),
                    MetadataResource.data_source_id.label('data_source_id'),
                    DataSource.name.label('data_source_name'),
                    Connection.type.label('data_source_type'),
                    literal(None).label('text_preview')
                )
                .select_from(MetadataResource)
                .join(DataSource, MetadataResource.data_source_id == DataSource.id)
                .outerjoin(domain_connection, domain_connection.c.data_source_id == DataSource.id)
                .outerjoin(Connection, domain_connection.c.connection_id == Connection.id)
                .filter(MetadataResource.data_source_id.in_(data_source_access_subquery))
            )

            if q:
                mr_query = mr_query.filter(MetadataResource.name.ilike(f"%{q}%"))

            queries_to_union.append(mr_query)

        # DataSource Tables query with data source info
        if "datasource_table" in wanted:
            dt_query = (
                select(
                    DataSourceTable.id.label('id'),
                    literal('datasource_table').label('type'),
                    DataSourceTable.name.label('name'),
                    DataSourceTable.datasource_id.label('data_source_id'),
                    DataSource.name.label('data_source_name'),
                    Connection.type.label('data_source_type'),
                    literal(None).label('text_preview')
                )
                .select_from(DataSourceTable)
                .join(DataSource, DataSourceTable.datasource_id == DataSource.id)
                .outerjoin(domain_connection, domain_connection.c.data_source_id == DataSource.id)
                .outerjoin(Connection, domain_connection.c.connection_id == Connection.id)
                .filter(DataSourceTable.is_active == True)
                .filter(DataSourceTable.datasource_id.in_(data_source_access_subquery))
            )

            if q:
                dt_query = dt_query.filter(DataSourceTable.name.ilike(f"%{q}%"))

            queries_to_union.append(dt_query)

        # Instructions query (for @ mentions) - only published instructions in the main build
        if "instruction" in wanted:
            from sqlalchemy import func, case, exists
            from app.models.instruction import instruction_data_source_association
            from app.models.instruction_build import InstructionBuild
            from app.models.build_content import BuildContent

            # Build text_preview: first 50 chars + "..." if longer
            text_preview_expr = case(
                (func.length(Instruction.text) > 50, func.substr(Instruction.text, 1, 50) + '...'),
                else_=Instruction.text
            )

            # Only include instructions that exist in the main build
            main_build_instruction_ids = (
                select(BuildContent.instruction_id)
                .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
                .where(
                    and_(
                        InstructionBuild.organization_id == organization.id,
                        InstructionBuild.is_main == True,
                        InstructionBuild.deleted_at == None
                    )
                )
            )

            inst_query = (
                select(
                    Instruction.id.label('id'),
                    literal('instruction').label('type'),
                    Instruction.title.label('name'),
                    literal(None).label('data_source_id'),
                    literal(None).label('data_source_name'),
                    literal(None).label('data_source_type'),
                    text_preview_expr.label('text_preview')
                )
                .filter(
                    and_(
                        Instruction.organization_id == organization.id,
                        Instruction.deleted_at == None,
                        Instruction.status == 'published',
                        Instruction.id.in_(main_build_instruction_ids)
                    )
                )
            )

            # Filter by data sources if specified
            if target_data_source_ids:
                # Include instructions that either:
                # 1. Have no data sources (global/general instructions)
                # 2. Have at least one of the target data sources
                has_no_data_sources = ~exists(
                    select(instruction_data_source_association.c.instruction_id)
                    .where(instruction_data_source_association.c.instruction_id == Instruction.id)
                )
                has_target_data_source = Instruction.id.in_(
                    select(instruction_data_source_association.c.instruction_id)
                    .where(instruction_data_source_association.c.data_source_id.in_(target_data_source_ids))
                )
                inst_query = inst_query.filter(
                    or_(has_no_data_sources, has_target_data_source)
                )

            if q:
                search_term = f"%{q}%"
                inst_query = inst_query.filter(
                    or_(
                        Instruction.title.ilike(search_term),
                        Instruction.text.ilike(search_term)
                    )
                )

            queries_to_union.append(inst_query)

        # Execute single UNION query if we have queries to run
        if queries_to_union:
            if len(queries_to_union) == 1:
                final_query = queries_to_union[0]
            else:
                final_query = union_all(*queries_to_union)
            
            result = await db.execute(final_query)
            for row in result.fetchall():
                item = {
                    "id": row.id,
                    "type": row.type,
                    "name": row.name,
                    "data_source_id": row.data_source_id,
                    "data_source_name": row.data_source_name,
                    "data_source_type": row.data_source_type,
                    "text_preview": row.text_preview
                }

                items.append(item)

        # Connection tools — only when scoped to specific data sources.
        # Runs outside the UNION to apply per-agent overlay logic cleanly.
        if "connection_tool" in wanted and target_data_source_ids:
            from app.models.connection_tool import ConnectionTool
            from app.models.data_source_connection_tool import DataSourceConnectionTool

            ct_q = (
                select(
                    ConnectionTool.id.label('id'),
                    ConnectionTool.name.label('name'),
                    ConnectionTool.description.label('description'),
                    Connection.id.label('connection_id'),
                    Connection.name.label('connection_name'),
                    Connection.type.label('connection_type'),
                    DataSourceConnectionTool.is_enabled.label('overlay_is_enabled'),
                    ConnectionTool.is_enabled.label('default_is_enabled'),
                )
                .select_from(ConnectionTool)
                .join(Connection, ConnectionTool.connection_id == Connection.id)
                .join(domain_connection, domain_connection.c.connection_id == Connection.id)
                .outerjoin(
                    DataSourceConnectionTool,
                    and_(
                        DataSourceConnectionTool.connection_tool_id == ConnectionTool.id,
                        DataSourceConnectionTool.data_source_id == domain_connection.c.data_source_id,
                        DataSourceConnectionTool.deleted_at.is_(None),
                    ),
                )
                .where(
                    domain_connection.c.data_source_id.in_(target_data_source_ids),
                    Connection.organization_id == organization.id,
                    ConnectionTool.deleted_at.is_(None),
                )
            )

            if q:
                ct_q = ct_q.where(
                    or_(
                        ConnectionTool.name.ilike(f"%{q}%"),
                        ConnectionTool.description.ilike(f"%{q}%"),
                    )
                )

            seen_tool_ids: set = set()
            for row in (await db.execute(ct_q)).fetchall():
                effective_enabled = (
                    row.overlay_is_enabled
                    if row.overlay_is_enabled is not None
                    else row.default_is_enabled
                )
                if not effective_enabled or row.id in seen_tool_ids:
                    continue
                seen_tool_ids.add(row.id)
                items.append({
                    "id": str(row.id),
                    "type": "connection_tool",
                    "name": row.name,
                    "data_source_id": None,
                    "data_source_name": row.connection_name,
                    "data_source_type": row.connection_type,
                    "text_preview": row.description,
                })

        return items

    async def _get_accessible_data_source_ids(
        self, 
        db: AsyncSession, 
        current_user: User, 
        organization: Organization
    ) -> List[str]:
        """Get list of data source IDs that the user has access to"""
        from app.core.permission_resolver import get_accessible_data_source_ids
        is_admin, accessible_ids = await get_accessible_data_source_ids(
            db, str(current_user.id), str(organization.id)
        )
        query = select(DataSource.id).filter(DataSource.organization_id == organization.id)
        if not is_admin:
            clauses = [DataSource.is_public == True]
            if accessible_ids:
                clauses.append(DataSource.id.in_(accessible_ids))
            query = query.filter(or_(*clauses))
        result = await db.execute(query)
        return [row[0] for row in result.fetchall()]

    async def _build_data_source_context(
        self,
        db: AsyncSession,
        organization: Organization,
        data_source_ids: List[str],
        current_user: Optional[User] = None,
    ) -> str:
        """Build a lightweight context string for selected data sources.

        The ids are caller-supplied, so with a ``current_user`` only the agents
        they can see are used. Others are dropped silently: an error naming
        them would itself confirm which ids exist.
        """
        if not data_source_ids:
            return ""

        stmt = (
            select(DataSource)
            .where(
                and_(
                    DataSource.id.in_(data_source_ids),
                    DataSource.organization_id == organization.id,
                )
            )
        )
        result = await db.execute(stmt)
        data_sources = result.scalars().all()
        if current_user is not None:
            from app.services.data_source_service import DataSourceService
            data_sources = await DataSourceService().filter_user_visible_data_sources(
                db, list(data_sources), current_user, organization
            )

        parts: list[str] = []
        for ds in data_sources:
            description = getattr(ds, "description", None) or ""
            parts.append(f"Data Source: {ds.name} - {description}".strip())
        return "\n".join(parts)
    
    async def _instruction_to_schema_with_references(
        self,
        db: AsyncSession,
        instruction,
        *,
        organization: Optional[Organization] = None,
        current_user: Optional[User] = None,
    ) -> InstructionSchema:
        """Convert instruction to schema with populated references.

        When ``organization``/``current_user`` are provided, the "Pending review"
        signal (``current_build_status``) is gated on the authoritative per-hunk
        review check — the SAME rule used by the list and by
        ``/instructions/pending-changes`` — so the detail never disagrees with
        the list about whether an instruction is pending.
        """
        # Convert to basic schema
        instruction_dict = InstructionSchema.from_orm(instruction).model_dump()

        if organization and current_user:
            from app.models.folder import Folder, folder_instructions
            from app.core.permission_resolver import resolve_permissions
            rights = await resolve_permissions(db, current_user.id, organization.id)
            folders = (await db.execute(select(Folder.id, Folder.name).join(folder_instructions)
                       .where(folder_instructions.c.instruction_id == instruction.id,
                              Folder.organization_id == organization.id))).all()
            instruction_dict["folders"] = [{"id": f.id, "name": f.name} for f in folders
                                           if rights.has_resource_permission("folder", f.id, "browse")]
            if folders or instruction.owner_folder_id:
                all_folders = {f.id for f in folders}
                if instruction.owner_folder_id:
                    all_folders.add(instruction.owner_folder_id)
                instruction_dict["can_manage_scope"] = (
                    all(rights.has_resource_permission("folder", fid, "manage_instructions") for fid in all_folders)
                    and all(rights.has_resource_permission("data_source", ds.id, "manage_instructions")
                            for ds in instruction.data_sources)
                    and (instruction.scope_mode == "targeted" or bool(instruction.data_sources)
                         or rights.has_org_permission("manage_instructions")))
                instruction_dict["can_review_scope"] = rights.has_org_permission("manage_instructions") or (
                    instruction_dict["can_manage_scope"]
                    and all(rights.has_resource_permission("folder", fid, "manage") for fid in all_folders)
                )
        # Evidence of the current version (stamped by AI create/edit tools) —
        # lets the detail view show why the AI suggested this instruction.
        try:
            if instruction.current_version_id:
                from app.models.instruction_version import InstructionVersion as _IV
                instruction_dict["evidence"] = (await db.execute(
                    select(_IV.evidence).where(_IV.id == str(instruction.current_version_id))
                )).scalar_one_or_none()
        except Exception:
            pass

        # Authoritative pending check (shared source of truth). None => caller
        # didn't supply org/user, fall back to the heuristic below.
        authoritative_pending = None
        if organization is not None and current_user is not None:
            try:
                _r = await self.review_hunks(
                    db, str(instruction.id), organization=organization, current_user=current_user
                )
                authoritative_pending = bool(_r and _r.get("suggestions"))
            except Exception:
                authoritative_pending = None

        # Look up the latest non-main build (draft / pending_approval) that
        # contains this instruction, so the UI can show an "unpublished build"
        # warning and offer a "View changes" affordance. is_main builds are
        # the live/published state and should not trigger the warning.
        try:
            from app.models.instruction_build import InstructionBuild
            from app.models.build_content import BuildContent
            from app.models.instruction_version import InstructionVersion as _IV
            from app.services.suggestion_merge import covers as _sm_covers
            iid = instruction.id
            # Current main version of this instruction (id + text).
            main_row = (await db.execute(
                select(BuildContent.instruction_version_id, _IV.text)
                .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
                .join(_IV, _IV.id == BuildContent.instruction_version_id)
                .where(
                    BuildContent.instruction_id == iid,
                    InstructionBuild.is_main == True,  # noqa: E712
                    InstructionBuild.deleted_at == None,  # noqa: E711
                ).limit(1)
            )).first()
            main_vid = str(main_row[0]) if main_row else None
            main_txt = main_row[1] if main_row else None
            # Candidate pending builds (newest first) with version + base.
            cand = (await db.execute(
                select(InstructionBuild.id, InstructionBuild.status, InstructionBuild.base_build_id,
                       BuildContent.instruction_version_id, _IV.text)
                .join(BuildContent, BuildContent.build_id == InstructionBuild.id)
                .join(_IV, _IV.id == BuildContent.instruction_version_id)
                .where(
                    BuildContent.instruction_id == iid,
                    InstructionBuild.is_main == False,  # noqa: E712
                    InstructionBuild.status.in_(['draft', 'pending_approval']),
                    InstructionBuild.deleted_at == None,  # noqa: E711
                    BuildContent.deleted_at == None,  # noqa: E711
                ).order_by(InstructionBuild.created_at.desc())
            )).all()
            base_ids = [str(b) for (_i, _s, b, _v, _t) in cand if b]
            base_vmap = {}
            if base_ids:
                for b_id, v_id in (await db.execute(
                    select(BuildContent.build_id, BuildContent.instruction_version_id)
                    .where(BuildContent.build_id.in_(base_ids), BuildContent.instruction_id == iid)
                )).all():
                    base_vmap[str(b_id)] = str(v_id)
            # Pick the latest build that is a REAL, non-no-op change — the same
            # rule the Review feed uses, so the status doesn't get stuck on a
            # stale leftover build after the instruction was promoted. A stale
            # sibling (base behind current) still counts as pending: its intended
            # change is rebased onto current in the review, so we don't exclude
            # it on freshness here either.
            for bid, st, base, vid, vtext in cand:
                vid = str(vid)
                if base:
                    base_vid = base_vmap.get(str(base))
                    changed = True if base_vid is None else (base_vid != vid)
                else:
                    changed = (main_vid != vid)
                if not changed:
                    continue
                # No-op vs current: exact match, or current already contains the
                # whole suggestion (its text is a pure-insertion subset of main).
                if main_txt is not None and (
                    (vtext or '') == (main_txt or '')
                    or _sm_covers(vtext or '', main_txt or '')
                ):
                    continue
                instruction_dict["current_build_id"] = str(bid)
                instruction_dict["current_build_status"] = st
                break
            # The authoritative review check wins when available: a build with no
            # LIVE hunk (already-applied / covered) must not read as pending.
            if authoritative_pending is False:
                instruction_dict["current_build_id"] = None
                instruction_dict["current_build_status"] = None
        except Exception as e:
            logger.warning(f"Failed to resolve current build for instruction {instruction.id}: {e}")

        # Populate primary_for: data sources that have this instruction as their primary
        try:
            from app.models.data_source import DataSource as DataSourceModel
            from app.schemas.data_source_schema import DataSourceMinimalSchema
            primary_result = await db.execute(
                select(DataSourceModel).where(
                    DataSourceModel.primary_instruction_id == str(instruction.id),
                    DataSourceModel.organization_id == instruction.organization_id,
                    DataSourceModel.deleted_at.is_(None),
                )
            )
            primary_ds = primary_result.scalars().all()
            instruction_dict["primary_for"] = [
                DataSourceMinimalSchema(
                    id=str(ds.id),
                    name=ds.name,
                    icon=getattr(ds, "icon", None),
                    # Input-only; lets the schema resolve icon_token (excluded
                    # from the dump, see DataSourceMinimalSchema).
                    connections=getattr(ds, "connections", None),
                ).model_dump()
                for ds in primary_ds
            ]
        except Exception as e:
            logger.warning(f"Failed to resolve primary_for for instruction {instruction.id}: {e}")

        # Populate the referenced objects for each reference
        if instruction.references:
            logger.debug(f"Populating {len(instruction.references)} references for instruction {instruction.id}")
            populated_references = []
            for ref in instruction.references:
                ref_data = ref.__dict__.copy()
                # Remove SQLAlchemy internal attributes
                ref_data = {k: v for k, v in ref_data.items() if not k.startswith('_')}
                
                # Fetch and add the referenced object
                referenced_obj = await self.reference_service._fetch_referenced_object(
                    db, ref.object_type, ref.object_id, instruction.organization_id
                )
                if referenced_obj:
                    if ref.object_type == "metadata_resource":
                        from app.schemas.metadata_resource_schema import MetadataResourceSchema
                        ref_data["object"] = MetadataResourceSchema.from_orm(referenced_obj).model_dump()
                        
                        # Add data source info for metadata resources
                        ds_info = await _resolve_reference_data_source(
                            db, referenced_obj.data_source_id, instruction.organization_id
                        )
                        if ds_info:
                            ref_data.update(ds_info)
                            ref_data["data_source_id"] = referenced_obj.data_source_id
                            
                    elif ref.object_type == "datasource_table":
                        from app.schemas.datasource_table_schema import DataSourceTableSchema
                        ref_data["object"] = DataSourceTableSchema.from_orm(referenced_obj).model_dump()
                        
                        # Add data source info for datasource tables
                        ds_info = await _resolve_reference_data_source(
                            db, referenced_obj.datasource_id, instruction.organization_id
                        )
                        if ds_info:
                            ref_data.update(ds_info)
                            ref_data["data_source_id"] = referenced_obj.datasource_id
                else:
                    logger.warning(f"Referenced object not found: type={ref.object_type}, id={ref.object_id}")
                
                # Always include the reference, even if the object couldn't be fetched
                populated_references.append(InstructionReferenceSchema(**ref_data))
            
            instruction_dict["references"] = populated_references
            logger.debug(f"Returning {len(populated_references)} populated references")
        else:
            logger.debug(f"No references found for instruction {instruction.id}")
        
        return InstructionSchema(**instruction_dict)
    
    async def _auto_finalize_build(
        self,
        db: AsyncSession,
        build,
        current_user: User,
        user_permissions: set,
        trigger_reliability: bool = True,
        *,
        expected_main_build_id: Optional[str] = None,
        enforce_expected_main: bool = False,
        resume: bool = False,
    ) -> bool:
        """
        Auto-finalize a build based on user permissions.

        ``resume`` continues a build that an earlier, failed call already
        submitted or approved; without it, one past draft is left as it is.

        - Admins: approve only (makes build ready, but doesn't auto-promote)
        - Non-admins: submit for approval only (admin must review)

        Note: Promoting to main requires explicit action (Publish/Deploy button)

        Returns True if finalization completed (or there was nothing to do),
        False if it failed (e.g. a concurrent transaction held the
        ``instruction_builds`` lock until ``lock_timeout`` fired). On failure
        the session is rolled back so the caller can keep using it — otherwise
        Postgres leaves the transaction in an aborted state and every
        subsequent statement (refresh / eager-load) blows up with an opaque
        500, which is the cascade behind the reported "stuck on loading" /
        "Could not refresh instance" failures.
        """

        # A failure below rolls the session back and expires ``build``; the
        # handlers log only this plain-string id, never an ORM attribute.
        build_id = str(build.id)
        try:
            # Only finalize if still in draft state
            if build.status != 'draft' and not (resume and not build.is_main
                                                and build.status in ('pending_approval', 'approved')):
                return True

            # Submit the build for approval
            if build.status == 'draft':
                await self.build_service.submit_build(db, build.id)

            # Auto-publish authority: org admins publish anything; agent admins
            # (per-agent `manage`) auto-publish builds scoped entirely to their
            # own agents. Otherwise the build stays pending for admin review.
            can_publish = await self._can_auto_publish_build(
                db, build, current_user, user_permissions
            )

            if can_publish:
                # Auto-approve and auto-promote to main
                if build.status != 'approved':
                    await self.build_service.approve_build(
                        db, build.id, approved_by_user_id=current_user.id
                    )
                if not build.is_main:
                    await self.build_service.promote_build(
                        db,
                        build.id,
                        user_id=current_user.id,
                        trigger_reliability=trigger_reliability,
                        expected_main_build_id=expected_main_build_id,
                        enforce_expected_main=enforce_expected_main,
                    )
                    logger.info(f"Auto-approved and promoted build {build.id} to main")
                else:
                    logger.info(f"Auto-approved build {build.id} (already main)")
            else:
                # No publish authority: leave in pending_approval for admin review
                logger.info(f"Build {build.id} submitted for admin approval (no publish authority)")

            # Single commit for all deferred audit logs from submit/approve/promote
            await db.commit()

            # Surface non-admin / AI suggestions in the admin Review feed (one
            # item per changed instruction × attached agent). Never block.
            if not can_publish and getattr(build, "source", "user") in ("user", "ai"):
                try:
                    from app.services.review_producers import emit_instruction_suggestions_for_build
                    await emit_instruction_suggestions_for_build(
                        db, str(build.organization_id), build,
                        why="A non-admin proposed this instruction change — review and accept or run an eval.",
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning("review: failed to emit suggestion for build %s: %s", build_id, describe_for_log(e))

            # Self Learning: a user manually proposing an instruction change is a
            # suggestion-creation site — run each affected agent's policy. Scoped
            # to source=='user' so AI/knowledge-harness builds (handled at the
            # harness site) and report training-mode builds are NOT double- or
            # wrongly-triggered here.
            if getattr(build, "source", "user") == "user":
                try:
                    from app.services.agent_reliability_service import AgentReliabilityService
                    AgentReliabilityService().schedule_for_suggestion(
                        organization_id=str(build.organization_id),
                        build_id=str(build.id),
                        user_id=str(current_user.id) if current_user else None,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning("Self Learning schedule failed for build %s: %s", build_id, describe_for_log(e))
            return True
        except Exception as e:
            # A DB error's text carries bound parameters (the instruction text).
            logger.warning("Failed to auto-finalize build %s: %s", build_id, describe_for_log(e))
            # Roll back so the session is usable again (a swallowed error would
            # otherwise leave an aborted Postgres transaction).
            try:
                await db.rollback()
            except Exception:
                pass
            if isinstance(e, HTTPException):
                raise
            # Don't fail the instruction operation here; the caller decides
            # whether a failed finalize is fatal (see create_instruction).
            return False
    
    async def _instructions_to_schema_with_references(self, db: AsyncSession, instructions) -> List[InstructionSchema]:
        """Convert multiple instructions to schemas with populated references."""
        result = []
        for instruction in instructions:
            schema = await self._instruction_to_schema_with_references(db, instruction)
            result.append(schema)
        return result
