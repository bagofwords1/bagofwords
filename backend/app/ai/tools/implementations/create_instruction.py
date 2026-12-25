"""Create Instruction Tool - Creates instructions during training mode exploration.

This tool allows the training mode agent to create instructions in real-time
as it discovers semantic rules. All instructions are added to a single draft
build that gets finalized when the training session ends.
"""

from typing import AsyncIterator, Dict, Any, Type
from pydantic import BaseModel
import logging

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai import instruction_quality
from app.ai.tools.schemas.create_instruction import CreateInstructionInput, CreateInstructionOutput
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)

logger = logging.getLogger(__name__)

# Minimum confidence to create an instruction
MIN_CONFIDENCE_THRESHOLD = 0.7

# Evidence is shown inline next to "AI suggested" in the Knowledge Explorer
# hunk review, so it must stay brief. Clamp gracefully instead of rejecting.
MAX_EVIDENCE_LENGTH = 280


def clamp_evidence(evidence) -> str | None:
    """Normalize evidence to one brief string (<= MAX_EVIDENCE_LENGTH chars)."""
    ev = (evidence or "").strip()
    if not ev:
        return None
    if len(ev) > MAX_EVIDENCE_LENGTH:
        ev = ev[: MAX_EVIDENCE_LENGTH - 1].rstrip() + "…"
    return ev


def instruction_title(data: CreateInstructionInput) -> str:
    """The given title, else the first sentence (or a cut) of the text."""
    if data.title:
        return data.title
    head = data.text[:100]
    return head.split('.')[0] + "." if '.' in head else head


def normalize_load_mode(load_mode: str) -> str:
    return load_mode if load_mode in {"always", "intelligent"} else "intelligent"


# Valid categories
VALID_CATEGORIES = {"general", "code_gen", "visualization", "dashboard", "system"}


class CreateInstructionTool(Tool):
    """Create instruction tool - creates reusable instructions during training mode.

    This tool is available only in training mode. It creates instructions that
    guide AI behavior for future analysis. Instructions are added to a draft
    build that gets finalized when the training session ends.
    """

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="create_instruction",
            description=(
                "ACTION: Create a new instruction that guides AI behavior. "
                "Only use when you have HIGH CONFIDENCE (>= 0.7) based on evidence from exploration. "
                "If confidence is lower, use 'clarify' tool to ask the user first. "
                "Instructions should capture non-obvious semantic rules that prevent mistakes.\n\n"
                "GENERALITY: An instruction must be a reusable rule (definition, convention, "
                "column semantics), never a record-level fact — a specific person's attribute, "
                "a hardcoded row/id, or an observed count/value. State the general rule the "
                "observation is an instance of; record-level facts are rejected "
                "(rejected_reason='overfit').\n\n"
                "BOUNDARY — rules vs facts: org instructions are rules that hold for ANYONE asking "
                "(definitions, metric logic, required filters, table/column meaning, shared conventions). "
                "A fact about one user (their work, projects, dates, their own shorthand) "
                "is memory, never an instruction.\n\n"
                "AUDIENCE: choose the selected folder or specific agents. Use destination=global only for an explicitly organization-wide rule. "
                "SCOPING — table_names: Use ONLY to narrow the rule to specific tables. "
                "OMIT table_names entirely for rules that apply broadly across the data source "
                "or org (e.g. naming conventions, general business rules, semantic conventions). "
                "Listing every table you inspected is wrong — it scopes the instruction to those "
                "tables and prevents it from loading in unrelated queries. When unsure, prefer "
                "OMITTING table_names; the user can scope later if needed.\n\n"
                "EVIDENCE: always set `evidence` — ONE short sentence (aim for under 150 "
                "characters) naming the source and the fact, e.g. \"inspect_data: orders.status "
                "includes cancelled/refunded.\" Reviewers see it next to the suggested change; "
                "no preamble, no restating the instruction."
            ),
            category="action",
            version="1.0.0",
            input_schema=CreateInstructionInput.model_json_schema(),
            output_schema=CreateInstructionOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=30,
            idempotent=False,
            required_permissions=["manage_instructions"],
            tags=["training", "instruction", "semantic-learning"],
            allowed_modes=["training", "knowledge"],
            examples=[
                {
                    "input": {
                        "text": "When calculating revenue, always exclude orders with status='cancelled' or status='refunded' to avoid double-counting.",
                        "category": "code_gen",
                        "confidence": 0.9,
                        "evidence": "inspect_data: orders.status includes 'cancelled' and 'refunded'.",
                        "load_mode": "intelligent",
                        "table_names": ["orders"]
                    },
                    "description": "Scoped: rule is specific to the orders table — list it in table_names so it loads when orders is queried."
                },
                {
                    "input": {
                        "text": "User status values: 1=active, 2=inactive, 3=banned. Always filter status=1 for active user counts.",
                        "category": "general",
                        "confidence": 0.95,
                        "evidence": "User confirmed status code meanings via clarify.",
                        "load_mode": "always",
                    },
                    "description": "Always-on rule for the chosen audience; omit table_names to apply across its tables."
                },
                {
                    "input": {
                        "text": "When summarizing the Music Store dataset at a high level, note that Chinook is the sample database behind it (artists, albums, tracks, customers, invoices, invoice lines).",
                        "category": "general",
                        "confidence": 0.9,
                        "evidence": "Schema inspection: Music Store matches the Chinook sample.",
                        "load_mode": "intelligent",
                    },
                    "description": "Agent-specific semantic note: applies across the data source — OMIT table_names rather than listing every table."
                },
                {
                    "input": {
                        "text": "The 'amount' column in transactions table is stored in cents. Always divide by 100 when displaying as currency.",
                        "category": "code_gen",
                        "confidence": 0.85,
                        "evidence": "inspect_data: amount values are cents (9999 = $99.99).",
                        "load_mode": "intelligent",
                        "table_names": ["transactions"]
                    },
                    "description": "Scoped: column-specific transformation — only relevant when transactions is queried."
                }
            ]
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return CreateInstructionInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateInstructionOutput

    async def _resolve_scope(self, db, organization, user, report, mode, data: CreateInstructionInput) -> Dict[str, Any]:
        """Where the instruction would land: folder, agents and table references.

        Raises when the user may not author there. Shared by the create path and
        the overfit rejection, which stores the answer so a person's later
        "Accept anyway" lands exactly where the agent meant it to.
        """
        from sqlalchemy import select
        from app.models.datasource_table import DataSourceTable
        from app.schemas.instruction_reference_schema import InstructionReferenceCreate
        from app.services.folder_knowledge import authoring_targets

        # Both knowledge-harness and training mode must only attach the
        # instruction to data sources that belong to the agent(s) being curated
        # — i.e. the data sources on the current report. This keeps a training
        # session's output scoped to the specific agent(s) and prevents an agent
        # admin from authoring org-wide (global) or cross-agent instructions.
        allowed_data_source_ids = None
        if mode in ("knowledge", "training") and report is not None:
            try:
                allowed_data_source_ids = {
                    str(ds.id) for ds in (report.data_sources or [])
                }
            except Exception:
                allowed_data_source_ids = set()

        targets = await authoring_targets(db, organization, user, report, "manage_instructions",
                                          data.destination, data.folder_id, data.data_source_ids)
        folder_id = None
        if targets is not None:
            folder_id, agent_ids = targets
            allowed_data_source_ids = set(agent_ids)

        # Look up tables by name to get data_source_ids and create references
        data_source_ids = set()
        references = []
        matched_table_names = []

        if data.table_names:
            # Build conditions to match table names (case-insensitive, with optional schema prefix)
            from sqlalchemy import or_, func
            from app.models.data_source import DataSource

            conditions = []
            for name in data.table_names:
                # Match exact name or schema.name pattern (case-insensitive)
                name_lower = name.lower()
                if '.' in name:
                    # Full qualified name provided - match exactly
                    conditions.append(func.lower(DataSourceTable.name) == name_lower)
                else:
                    # Simple name - match name directly or as suffix after schema prefix
                    conditions.append(func.lower(DataSourceTable.name) == name_lower)
                    conditions.append(func.lower(DataSourceTable.name).like(f'%.{name_lower}'))

            if conditions:
                # Join through DataSource to filter by organization. In
                # knowledge-harness mode, additionally restrict to data
                # sources attached to the current report so the instruction
                # cannot be scoped to an unrelated datasource.
                where_clauses = [
                    DataSource.organization_id == str(organization.id),
                    or_(*conditions),
                ]
                if allowed_data_source_ids is not None:
                    if not allowed_data_source_ids:
                        # Report has no datasources — skip table resolution entirely
                        where_clauses.append(DataSource.id.in_([]))
                    else:
                        where_clauses.append(
                            DataSource.id.in_(list(allowed_data_source_ids))
                        )

                stmt = (
                    select(DataSourceTable)
                    .join(DataSource, DataSourceTable.datasource_id == DataSource.id)
                    .where(*where_clauses)
                )
                result = await db.execute(stmt)
                tables = result.scalars().all()

                for table in tables:
                    # Collect data source IDs
                    if table.datasource_id:
                        data_source_ids.add(table.datasource_id)

                    # Create reference for intelligent loading
                    references.append(InstructionReferenceCreate(
                        object_type="datasource_table",
                        object_id=str(table.id),
                        relation_type="scope",
                        display_text=table.name,
                    ))
                    matched_table_names.append(table.name)

        # Guarantee agent-scoping: an instruction whose tables didn't resolve
        # (or that references no tables at all — a common "always-on" rule)
        # still applies to the agent(s) being trained rather than silently
        # becoming a global, org-wide instruction. Falls back to the report's
        # data sources in knowledge/training mode.
        if targets is not None:
            data_source_ids = set(agent_ids)
        elif not data_source_ids and allowed_data_source_ids:
            data_source_ids = set(allowed_data_source_ids)

        if not folder_id:
            if not data_source_ids and data.destination != "global":
                raise ValueError("Choose a folder or agents, or explicitly request an organization-wide instruction.")
            from app.services.instruction_authority import require_scope_authority
            await require_scope_authority(db, user, organization, sorted(data_source_ids))

        return {
            "folder_id": folder_id,
            "data_source_ids": [str(d) for d in data_source_ids],
            "references": references,
            "table_names": matched_table_names,
        }

    async def _overfit_proposal(self, runtime_ctx: Dict[str, Any], data: CreateInstructionInput) -> Dict[str, Any] | None:
        """What "Accept anyway" would create, or None when this user could not
        author it anyway (the rejection then stays final)."""
        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        if not db or not organization:
            return None
        try:
            scope = await self._resolve_scope(
                db, organization, runtime_ctx.get("user"), runtime_ctx.get("report"),
                runtime_ctx.get("mode"), data,
            )
        except Exception as e:
            logger.info("Overfit rejection is not overridable: %s", e)
            return None
        return {
            "text": data.text,
            "title": instruction_title(data),
            "category": data.category,
            "load_mode": normalize_load_mode(data.load_mode),
            "evidence": clamp_evidence(data.evidence),
            "folder_id": scope["folder_id"],
            "data_source_ids": scope["data_source_ids"],
            "references": [r.model_dump() for r in scope["references"]],
        }

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        """Execute create_instruction - adds instruction to training session's draft build."""

        try:
            data = CreateInstructionInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(
                type="tool.error",
                payload={
                    "error": f"Invalid input: {str(e)}",
                    "code": "INVALID_INPUT"
                }
            )
            return

        yield ToolStartEvent(
            type="tool.start",
            payload={
                "text_preview": data.text[:100] + "..." if len(data.text) > 100 else data.text,
                "category": data.category,
                "confidence": data.confidence,
            }
        )

        # Validate confidence threshold
        if data.confidence < MIN_CONFIDENCE_THRESHOLD:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": CreateInstructionOutput(
                        success=False,
                        message=f"Confidence {data.confidence} is below minimum threshold {MIN_CONFIDENCE_THRESHOLD}. Use clarify tool to gather more evidence first.",
                        rejected_reason="low_confidence"
                    ).model_dump(),
                    "observation": {
                        "summary": f"Instruction rejected: confidence {data.confidence} < {MIN_CONFIDENCE_THRESHOLD}",
                        "artifacts": [],
                    },
                }
            )
            return

        # Validate category
        if data.category not in VALID_CATEGORIES:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": CreateInstructionOutput(
                        success=False,
                        message=f"Invalid category '{data.category}'. Must be one of: {', '.join(VALID_CATEGORIES)}",
                        rejected_reason="invalid_category"
                    ).model_dump(),
                    "observation": {
                        "summary": f"Instruction rejected: invalid category '{data.category}'",
                        "artifacts": [],
                    },
                }
            )
            return


        # Generality gate: an independent critic rejects instructions whose
        # substance is a record-level fact (one person's attribute, a
        # hardcoded row id, an observed count/value). Fails open — see
        # app/ai/instruction_quality.py.
        gate_llm = instruction_quality.resolve_gate_llm(runtime_ctx)
        gate_ok, gate_reason = await instruction_quality.check_instruction_generality(
            data.text, gate_llm
        )
        if not gate_ok:
            reason_txt = gate_reason or "the instruction states a record-level fact"
            # The critic is one small-model verdict, so a person may overrule
            # it from the card (see instruction_override_service). The agent
            # can't: the observation says nothing about it.
            proposal = await self._overfit_proposal(runtime_ctx, data)
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": CreateInstructionOutput(
                        success=False,
                        message=(
                            f"Rejected as overfit: {reason_txt} "
                            "Standing instructions must be reusable rules, not facts about "
                            "specific records, people, or observed values. Either restate the "
                            "learning as the general rule it is an instance of (without the "
                            "record-specific detail), or skip capturing it."
                        ),
                        rejected_reason="overfit",
                        rejected_detail=gate_reason,
                        proposal=proposal,
                    ).model_dump(),
                    "observation": {
                        "summary": f"Instruction rejected as overfit: {reason_txt}",
                        "artifacts": [],
                    },
                }
            )
            return

        # Get required context from runtime
        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        training_build_id = runtime_ctx.get("training_build_id")
        agent_execution_id = runtime_ctx.get("agent_execution_id")
        report = runtime_ctx.get("report")

        mode = runtime_ctx.get("mode")

        if not all([db, organization]):
            yield ToolErrorEvent(
                type="tool.error",
                payload={
                    "error": "Missing required runtime context (db, organization)",
                    "code": "MISSING_CONTEXT"
                }
            )
            return

        try:
            from app.services.instruction_service import InstructionService
            from app.services.build_service import BuildService
            from app.schemas.instruction_schema import InstructionCreate

            scope = await self._resolve_scope(db, organization, user, report, mode, data)
            folder_id = scope["folder_id"]
            data_source_ids = scope["data_source_ids"]
            references = scope["references"]
            matched_table_names = scope["table_names"]

            instruction_service = InstructionService()
            build_service = BuildService()

            # Lazy build creation: the harness no longer pre-seeds a draft;
            # the first create/edit in a session creates it and writes the
            # id back into runtime_ctx so subsequent tool calls share it.
            # agent_v2 captures the id back from runtime_ctx after each tool
            # call so the harness can submit the build at the end.
            build = None
            if training_build_id:
                build = await build_service.get_build(db, training_build_id)

            if not build:
                build = await build_service.get_or_create_draft_build(
                    db=db,
                    org_id=str(organization.id),
                    source='ai',
                    user_id=str(user.id) if user else None,
                    agent_execution_id=agent_execution_id,
                )
                runtime_ctx["training_build_id"] = str(build.id)
                logger.info(f"Lazy-created draft build {build.id} on first create_instruction (mode={mode}, agent_execution_id={agent_execution_id})")

            title = instruction_title(data)
            load_mode = normalize_load_mode(data.load_mode)

            # Create the instruction as a draft (pending admin approval) but
            # stage the version with status="published" so promote_build flips
            # the live row when the training build is approved. Planner loaders
            # (legacy status-based fallback) read inst.status, so it must end
            # up "published" once approved.
            instruction_data = InstructionCreate(
                text=data.text,
                title=title,
                category=data.category,
                load_mode=load_mode,
                data_source_ids=data_source_ids,
                references=references,
                status="draft",
            )

            # Create instruction (without auto-finalizing build - we do that at session end)
            if folder_id:
                from app.services.folder_service import lock_tree
                from app.services.folder_knowledge import require_capability
                await lock_tree(db, organization, user)
                await require_capability(db, organization, user, folder_id, "manage_instructions")
            instruction = await instruction_service.create_instruction(
                db=db,
                instruction_data=instruction_data,
                current_user=user,
                organization=organization,
                folder_id=folder_id,
                build=build,  # Pass build object
                auto_finalize=False,  # Don't finalize yet - wait for session end
                agent_execution_id=agent_execution_id,  # Link to training session for tracking
                version_status_override="published",
                evidence=clamp_evidence(data.evidence),
            )

            ref_count = len(references)
            tables_str = ", ".join(matched_table_names) if matched_table_names else "none"
            logger.info(
                f"Created instruction {instruction.id} in training build {build.id}: "
                f"'{title}' (confidence={data.confidence}, category={data.category}, "
                f"load_mode={load_mode}, tables=[{tables_str}])"
            )

            output_dict = CreateInstructionOutput(
                success=True,
                instruction_id=str(instruction.id),
                title=title,
                build_id=str(build.id) if build else None,
                message=f"Instruction created successfully: {title}",
                text=data.text,
            ).model_dump()
            output_dict["folder_id"] = folder_id
            output_dict["data_source_ids"] = data_source_ids

            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": output_dict,
                    "observation": {
                        "folder_id": folder_id,
                        "data_source_ids": output_dict["data_source_ids"],
                        "summary": f"Created instruction: {title} (confidence={data.confidence}, load_mode={load_mode}, tables={ref_count})",
                        # The stored text, mirroring edit_instruction. The model
                        # just wrote this, so it is an echo — but it is the
                        # STORED form, and a later edit_instruction must anchor
                        # on exactly that. Returning it means an instruction
                        # created and then refined in one session never has to
                        # guess what it is anchoring against.
                        "new_text": data.text,
                        "artifacts": [
                            {
                                "type": "instruction",
                                "id": str(instruction.id),
                                "title": title,
                                "category": data.category,
                                "load_mode": load_mode,
                                "table_count": ref_count,
                                "tables": matched_table_names,
                            }
                        ],
                    },
                }
            )

        except Exception as e:
            logger.exception(f"Failed to create instruction: {e}")
            yield ToolErrorEvent(
                type="tool.error",
                payload={
                    "error": f"Failed to create instruction: {str(e)}",
                    "code": "CREATE_FAILED"
                }
            )
