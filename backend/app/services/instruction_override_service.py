"""A person's answer to an instruction the overfit check rejected.

``create_instruction`` rejects record-level text before anything is stored and
leaves a ``proposal`` (text + resolved scope) in the tool's ``result_json``.
Here a person overrules that verdict ("Accept anyway") or puts it away
("Dismiss"). The decision is written back to the same row, under ``override``:

    {"state": "accepting" | "accepted" | "dismissed", "by": user_id, "at": iso}

The text and scope come from the stored proposal, never from the request.
"""
import datetime as _dt
import logging
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.tool_execution import ToolExecution
from app.models.user import User
from app.services.build_service import BuildService
from app.services.instruction_service import InstructionService

logger = logging.getLogger(__name__)

# A claim older than this belongs to a request that died half way.
CLAIM_TTL = _dt.timedelta(minutes=2)

instruction_service = InstructionService()
build_service = BuildService()


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)


def _claim_is_live(override: dict) -> bool:
    try:
        return _now() - _dt.datetime.fromisoformat(override["at"]) < CLAIM_TTL
    except (KeyError, TypeError, ValueError):
        return False


def _payload(result: dict, *, pending_review: bool = False) -> dict:
    return {
        "state": (result.get("override") or {}).get("state"),
        "instruction_id": result.get("instruction_id"),
        "pending_review": pending_review or bool((result.get("override") or {}).get("pending_review")),
    }


async def _swap_result(db: AsyncSession, te_id: str, seen_at, result: dict) -> bool:
    """Write ``result`` only if nobody wrote the row since ``seen_at``. The
    compare-and-swap is what keeps two clicks from creating two instructions,
    on SQLite as well as PostgreSQL."""
    done = await db.execute(
        update(ToolExecution)
        .where(ToolExecution.id == te_id, ToolExecution.updated_at == seen_at)
        .values(result_json=result, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return done.rowcount == 1


async def _require_authority(db, user, organization, proposal: dict) -> None:
    """The same authority as authoring the instruction by hand."""
    from app.services.folder_knowledge import require_capability
    from app.services.instruction_authority import require_scope_authority

    if proposal.get("folder_id"):
        await require_capability(db, organization, user, proposal["folder_id"], "manage_instructions")
    else:
        await require_scope_authority(db, user, organization, proposal.get("data_source_ids") or [])


async def resolve_rejected_instruction(
    db: AsyncSession, te: ToolExecution, *, action: str,
    organization: Organization, current_user: User,
) -> dict:
    """Accept or dismiss a rejected instruction. Repeating the same action
    returns the first answer; the opposite one is a 409."""
    result = te.result_json if isinstance(te.result_json, dict) else {}
    proposal = result.get("proposal")
    if te.tool_name != "create_instruction" or not isinstance(proposal, dict):
        raise HTTPException(status_code=409, detail="This step has no rejected instruction to review")
    await _require_authority(db, current_user, organization, proposal)

    # Plain values: the commits below expire the ORM objects.
    te_id, seen_at, agent_execution_id = str(te.id), te.updated_at, str(te.agent_execution_id)
    override = result.get("override") or {}
    wanted = "accepted" if action == "accept" else "dismissed"
    if override.get("state") == wanted:
        return _payload(result)
    if override.get("state") in ("accepted", "dismissed") or _claim_is_live(override):
        raise HTTPException(status_code=409, detail="This instruction was already reviewed")

    stamp = {"by": str(current_user.id), "at": _now().isoformat()}
    if action == "dismiss":
        result = {**result, "override": {**stamp, "state": "dismissed"}}
        if not await _swap_result(db, te_id, seen_at, result):
            raise HTTPException(status_code=409, detail="This instruction was already reviewed")
        return _payload(result)

    if not await _swap_result(db, te_id, seen_at, {**result, "override": {**stamp, "state": "accepting"}}):
        raise HTTPException(status_code=409, detail="This instruction was already reviewed")
    try:
        instruction_id, pending_review = await _create(
            db, proposal, agent_execution_id, organization, current_user)
    except BaseException:
        # Release the claim so the person can try again.
        await db.rollback()
        await _store(db, te_id, result)
        raise

    accepted = {
        **result,
        "success": True,
        "rejected_reason": None,
        "instruction_id": instruction_id,
        "title": proposal.get("title"),
        "text": proposal["text"],
        "message": "The user accepted this instruction after the overfit check rejected it.",
        "folder_id": proposal.get("folder_id"),
        "data_source_ids": proposal.get("data_source_ids") or [],
        "override": {**stamp, "state": "accepted", "reason": "overfit", "pending_review": pending_review},
    }
    await _store(db, te_id, accepted)
    return _payload(accepted)


async def _store(db: AsyncSession, te_id: str, result: dict) -> None:
    """Unconditional write by the holder of the claim."""
    await db.execute(
        update(ToolExecution).where(ToolExecution.id == te_id)
        .values(result_json=result, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def _create(
    db: AsyncSession, proposal: dict, agent_execution_id: Optional[str],
    organization: Organization, current_user: User,
) -> tuple[str, bool]:
    """Create the instruction in a build of its own and finalize it. Returns
    its id and whether it still waits for someone else's approval."""
    from app.models.datasource_table import DataSourceTable
    from app.schemas.instruction_reference_schema import InstructionReferenceCreate
    from app.schemas.instruction_schema import InstructionCreate
    from app.services.folder_knowledge import require_capability
    from app.services.folder_service import lock_tree

    # Tables can go away between the rejection and the click; the rule still
    # holds for the ones that are left.
    references = proposal.get("references") or []
    if references:
        live = set((await db.scalars(select(DataSourceTable.id).where(
            DataSourceTable.id.in_([r["object_id"] for r in references])
        ))).all())
        references = [r for r in references if r["object_id"] in live]

    build = await build_service.create_build(
        db, organization.id, source="user", user_id=current_user.id, copy_from_main=True,
    )
    build_id = str(build.id)
    folder_id = proposal.get("folder_id")
    if folder_id:
        await lock_tree(db, organization, current_user)
        await require_capability(db, organization, current_user, folder_id, "manage_instructions")
    instruction = await instruction_service.create_instruction(
        db,
        InstructionCreate(
            text=proposal["text"],
            title=proposal.get("title"),
            category=proposal.get("category") or "general",
            load_mode=proposal.get("load_mode") or "intelligent",
            data_source_ids=proposal.get("data_source_ids") or [],
            references=[InstructionReferenceCreate(**r) for r in references],
            status="draft",
        ),
        current_user, organization,
        folder_id=folder_id,
        build=build,
        agent_execution_id=agent_execution_id,
        version_status_override="published",
        evidence=proposal.get("evidence"),
    )
    instruction_id = str(instruction.id)
    finalized = await build_service.get_build(db, build_id)
    return instruction_id, not (finalized and finalized.is_main)
